#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/resource.h>
#include <unordered_map>
#include <vector>

namespace {

using Address = uint32_t;
using Id = uint32_t;
constexpr size_t page_size = 64;

enum class Mode { Idle, Full, Minor };
enum class Color : uint8_t { White, Gray, Black };
enum class Slot { S0, S1, W0, W1 };

struct Object {
    uint64_t payload = 0;
    Id id = 0;
    std::array<Address, 2> strong{};
    std::array<Address, 2> weak{};
    Color color = Color::White;
    uint8_t age = 0;
    bool old = false;
};

struct Page {
    std::array<Object, page_size> slots{};
    bool dirty = false;
};

const char* name(Mode mode) {
    switch (mode) {
    case Mode::Full: return "full";
    case Mode::Minor: return "minor";
    case Mode::Idle: return "idle";
    }
    throw std::logic_error("invalid mode");
}

void print_address(std::ostream& out, Address address) {
    if (address == 0) out << "null";
    else out << address;
}

void print_pair(std::ostream& out, const std::array<Address, 2>& slots) {
    out << '[';
    print_address(out, slots[0]);
    out << ',';
    print_address(out, slots[1]);
    out << ']';
}

class Heap {
public:
    Address create(Id id, bool old, uint64_t payload) {
        if (address(id) || id == 0) throw std::runtime_error("object ID already in use or zero");
        Address at;
        if (!free_.empty()) {
            at = free_.back();
            free_.pop_back();
        } else {
            if (span_ == std::numeric_limits<Address>::max()) {
                throw std::runtime_error("heap address space exhausted");
            }
            at = ++span_;
            if (page_index(at) == pages_.size()) pages_.emplace_back();
        }
        Object& obj = slot(at);
        obj = Object{};
        obj.id = id;
        obj.old = old;
        obj.payload = payload;
        if (collects(obj)) obj.color = Color::Black;
        addresses_.emplace(id, at);
        if (!old) young_.push_back(at);
        return at;
    }

    Address address(Id id) const {
        const auto it = addresses_.find(id);
        return it == addresses_.end() ? 0 : it->second;
    }

    const Object* get(Address at) const {
        if (at == 0 || at > span_ || slot(at).id == 0) return nullptr;
        return &slot(at);
    }

    size_t live() const { return addresses_.size(); }
    bool is_root(Address at) const { return roots_.count(at) != 0; }

    void root_add(Address at) {
        roots_.insert(at);
        shade(at);
    }

    void root_del(Address at) { roots_.erase(at); }

    void set(Address at, Slot field, Address target) {
        Object& obj = slot(at);
        const Object* next = get(target);
        const bool weak = field == Slot::W0 || field == Slot::W1;
        if (mode_ == Mode::Minor && obj.old && next && !next->old) dirty(page_index(at));
        if (weak) {
            obj.weak[field == Slot::W0 ? 0 : 1] = target;
            return;
        }
        Address& edge = obj.strong[field == Slot::S0 ? 0 : 1];
        edge = target;
        if (obj.color == Color::Gray) shade(target);
    }

    void begin(Mode mode) {
        if (mode_ != Mode::Idle) throw std::runtime_error("collection already active");
        mode_ = mode;
        scanned_ = 0;
        for (Address root : roots_) shade(root);
        if (mode_ == Mode::Minor) {
            // Cards stay recorded across cycles while any old-to-young slot remains.
            size_t retained = 0;
            for (size_t page : dirty_pages_) {
                bool has_young = false;
                visit_page(page, [&](Object& obj) {
                    for (Address edge : obj.strong) {
                        has_young |= is_young(edge);
                        shade(edge);
                    }
                    for (Address edge : obj.weak) has_young |= is_young(edge);
                });
                pages_[page].dirty = has_young;
                if (has_young) dirty_pages_[retained++] = page;
            }
            dirty_pages_.resize(retained);
        }
    }

    void step(uint64_t budget) {
        if (mode_ == Mode::Idle || budget == 0) return;
        while (budget-- != 0 && !gray_.empty()) {
            const Address at = gray_.back();
            gray_.pop_back();
            Object& obj = slot(at);
            for (Address edge : obj.strong) shade(edge);
            obj.color = Color::Black;
            ++scanned_;
        }
        if (gray_.empty()) sweep();
    }

    void collect(Mode mode) {
        finish();
        begin(mode);
        finish();
    }

    void compact() {
        finish();
        std::vector<Address> forwarding(size_t(span_) + 1);
        Address end = 0;
        for (size_t at = 1; at <= span_; ++at) {
            if (slot(at).id != 0) forwarding[at] = ++end;
        }

        std::set<Address> new_roots;
        for (Address root : roots_) new_roots.insert(forwarding[root]);
        roots_.swap(new_roots);

        young_.clear();
        for (size_t at = 1; at <= span_; ++at) {
            const Address dest = forwarding[at];
            if (dest == 0) continue;
            Object obj = slot(at);
            slot(dest) = obj;
            addresses_.at(obj.id) = dest;
            if (!obj.old) young_.push_back(dest);
        }
        span_ = end;
        pages_.resize((size_t(span_) + page_size - 1) / page_size);
        if (span_ % page_size != 0) {
            auto& last = pages_.back().slots;
            std::fill(last.begin() + span_ % page_size, last.end(), Object{});
        }
        free_.clear();
        dirty_pages_.clear();
        for (Page& page : pages_) page.dirty = false;
        for (size_t at = 1; at <= span_; ++at) remember(at);
    }

    size_t holes() const { return span_ - live(); }
    double fragmentation() const { return span_ == 0 ? 0.0 : double(holes()) / span_; }

    void snapshot(std::ostream& out, const std::string& tag) const {
        out << "{\"tag\":\"" << tag << "\",\"mode\":\"" << name(mode_)
            << "\",\"scanned\":" << scanned_ << ",\"span\":" << span_
            << ",\"holes\":" << holes() << ",\"roots\":[";
        bool comma = false;
        for (Address root : roots_) {
            if (comma) out << ',';
            out << root;
            comma = true;
        }
        out << "],\"objects\":[";
        std::vector<Id> ids;
        ids.reserve(live());
        for (const auto& item : addresses_) ids.push_back(item.first);
        std::sort(ids.begin(), ids.end());
        comma = false;
        for (Id id : ids) {
            const Address at = address(id);
            const Object& obj = slot(at);
            if (comma) out << ',';
            out << "{\"id\":" << id << ",\"addr\":" << at
                << ",\"gen\":\"" << (obj.old ? 'O' : 'Y') << "\",\"age\":" << unsigned(obj.age)
                << ",\"payload\":" << obj.payload << ",\"strong\":";
            print_pair(out, obj.strong);
            out << ",\"weak\":";
            print_pair(out, obj.weak);
            out << '}';
            comma = true;
        }
        out << "]}\n";
    }

private:
    static size_t page_index(Address at) { return (at - 1) / page_size; }
    Object& slot(Address at) { return pages_[page_index(at)].slots[(at - 1) % page_size]; }
    const Object& slot(Address at) const { return pages_[page_index(at)].slots[(at - 1) % page_size]; }

    bool collects(const Object& obj) const {
        return mode_ == Mode::Full || (mode_ == Mode::Minor && !obj.old);
    }

    bool is_young(Address at) const {
        const Object* obj = get(at);
        return obj && !obj->old;
    }

    void shade(Address at) {
        if (mode_ == Mode::Idle) return;
        const Object* obj = get(at);
        if (obj && collects(*obj) && obj->color == Color::White) {
            slot(at).color = Color::Gray;
            gray_.push_back(at);
        }
    }

    void dirty(size_t page) {
        if (!pages_[page].dirty) {
            pages_[page].dirty = true;
            dirty_pages_.push_back(page);
        }
    }

    void remember(Address at) {
        const Object& obj = slot(at);
        if (!obj.old) return;
        for (Address edge : obj.strong) {
            if (is_young(edge)) dirty(page_index(at));
        }
        for (Address edge : obj.weak) {
            if (is_young(edge)) dirty(page_index(at));
        }
    }

    template <class Visit>
    void visit_page(size_t page, Visit visit) {
        for (Object& obj : pages_[page].slots) {
            if (obj.id != 0 && obj.old) visit(obj);
        }
    }

    bool dies(const Object& obj) const { return collects(obj) && obj.color == Color::White; }

    void clear_weak(Object& obj) {
        for (Address& edge : obj.weak) {
            const Object* target = get(edge);
            if (!target) edge = 0;
        }
    }

    void dispose(Address at) {
        Object& obj = slot(at);
        if (dies(obj)) {
            addresses_.erase(obj.id);
            obj = Object{};
            free_.push_back(at);
            return;
        }
        obj.color = Color::White;
        if (mode_ == Mode::Minor && ++obj.age == 2) obj.old = true;
    }

    void sweep() {
        // Read all mark states before changing them or releasing any address.
        if (mode_ == Mode::Full) {
            for (size_t at = 1; at <= span_; ++at) {
                Object& obj = slot(at);
                if (obj.id != 0 && !dies(obj)) clear_weak(obj);
            }
            for (size_t at = 1; at <= span_; ++at) {
                if (slot(at).id != 0) dispose(at);
            }
        } else {
            for (size_t page : dirty_pages_) {
                visit_page(page, [&](Object& obj) { clear_weak(obj); });
            }
            for (Address at : young_) {
                Object& obj = slot(at);
                if (!dies(obj)) clear_weak(obj);
            }
            for (Address at : young_) dispose(at);
        }

        size_t retained = 0;
        for (Address at : young_) {
            const Object* obj = get(at);
            if (obj && !obj->old) young_[retained++] = at;
            if (mode_ == Mode::Minor && obj && obj->old) remember(at);
        }
        young_.resize(retained);
        mode_ = Mode::Idle;
    }

    void finish() { step(std::numeric_limits<uint64_t>::max()); }

    std::vector<Page> pages_;
    std::unordered_map<Id, Address> addresses_;
    std::set<Address> roots_;
    std::vector<Address> free_;
    std::vector<Address> gray_;
    std::vector<Address> young_;
    std::vector<size_t> dirty_pages_;
    Address span_ = 0;
    Mode mode_ = Mode::Idle;
    uint64_t scanned_ = 0;
};

template <class T>
T number(std::string_view text) {
    T value{};
    const auto result = std::from_chars(text.data(), text.data() + text.size(), value);
    if (result.ec != std::errc{} || result.ptr != text.data() + text.size()) {
        throw std::runtime_error("invalid unsigned integer");
    }
    return value;
}

Id object_id(std::string_view word) {
    Id id = number<Id>(word);
    if (id == 0) throw std::runtime_error("object ID must be positive");
    return id;
}

Address resolve(const Heap& heap, const std::string& word) {
    Address at = heap.address(object_id(word));
    if (!at) throw std::runtime_error("unknown object ID");
    return at;
}

Slot parse_slot(const std::string& word) {
    if (word == "s0") return Slot::S0;
    if (word == "s1") return Slot::S1;
    if (word == "w0") return Slot::W0;
    if (word == "w1") return Slot::W1;
    throw std::runtime_error("unknown field");
}

bool parse_generation(const std::string& word) {
    if (word == "Y") return false;
    if (word == "O") return true;
    throw std::runtime_error("unknown generation");
}

Mode parse_mode(const std::string& word) {
    if (word == "FULL") return Mode::Full;
    if (word == "MINOR") return Mode::Minor;
    throw std::runtime_error("unknown collection mode");
}

void arity(const std::vector<std::string>& words, size_t expected) {
    if (words.size() != expected) throw std::runtime_error("wrong number of arguments");
}

void command(Heap& heap, const std::vector<std::string>& words) {
    const auto& cmd = words[0];
    if (cmd == "NEW_OBJ") {
        arity(words, 4);
        heap.create(object_id(words[1]), parse_generation(words[2]), number<uint64_t>(words[3]));
    } else if (cmd == "SET_FIELD") {
        arity(words, 4);
        heap.set(resolve(heap, words[1]), parse_slot(words[2]),
                 words[3] == "null" ? 0 : resolve(heap, words[3]));
    } else if (cmd == "ROOT_ADD" || cmd == "ROOT_DEL") {
        arity(words, 2);
        if (cmd == "ROOT_ADD") heap.root_add(resolve(heap, words[1]));
        else heap.root_del(heap.address(object_id(words[1])));
    } else if (cmd == "GC_BEGIN" || cmd == "GC_STEP") {
        arity(words, 2);
        if (cmd == "GC_BEGIN") heap.begin(parse_mode(words[1]));
        else heap.step(number<uint64_t>(words[1]));
    } else if (cmd == "GC_FULL" || cmd == "GC_MINOR" || cmd == "COMPACT") {
        arity(words, 1);
        if (cmd == "COMPACT") heap.compact();
        else heap.collect(cmd == "GC_FULL" ? Mode::Full : Mode::Minor);
    } else if (cmd == "SNAPSHOT") {
        arity(words, 2);
        const auto& tag = words[1];
        if (tag.size() > 64 || tag.find_first_not_of(
                "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-") != std::string::npos) {
            throw std::runtime_error("invalid snapshot tag");
        }
        heap.snapshot(std::cout, tag);
    } else {
        throw std::runtime_error("unknown command");
    }
}

int run_trace(const char* path) {
    std::ifstream input(path);
    if (!input) throw std::runtime_error("cannot open trace");
    Heap heap;
    size_t line_number = 0;
    for (std::string line; std::getline(input, line);) {
        ++line_number;
        const size_t comment = line.find('#');
        if (comment != std::string::npos) line.resize(comment);
        std::istringstream row(line);
        std::vector<std::string> words;
        for (std::string word; row >> word;) words.push_back(word);
        try {
            if (!words.empty()) command(heap, words);
        } catch (const std::exception& error) {
            throw std::runtime_error("line " + std::to_string(line_number) + ": " + error.what());
        }
    }
    if (input.bad()) throw std::runtime_error("cannot read trace");
    return 0;
}

uint64_t payload_for(Id id) {
    uint64_t value = uint64_t(id) + 0x9e3779b97f4a7c15ULL;
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

struct Report {
    size_t allocations = 0;
    size_t writes = 0;
    size_t full_cycles = 0;
    size_t minor_cycles = 0;
    size_t compactions = 0;
    size_t live_lost = 0;
    size_t dead_leaked = 0;
    size_t dangling_weak = 0;
    size_t graph_errors = 0;
    uint64_t checksum = 14695981039346656037ULL;
    double fragmentation = 0.0;
};

struct Group {
    explicit Group(Id first) : dead_a(first), owner(first + 1), dead_b(first + 2),
                               a(first + 3), observer_target(first + 4), b(first + 5) {}
    Id dead_a, owner, dead_b, a, observer_target, b;
};

void verify_group(const Heap& heap, const Group& group, Report& report, bool digest) {
    for (Id dead : {group.dead_a, group.dead_b, group.observer_target}) {
        report.dead_leaked += heap.address(dead) != 0;
    }
    const Address owner = heap.address(group.owner);
    const Address a = heap.address(group.a);
    const Address b = heap.address(group.b);
    struct Expected {
        Id id;
        std::array<Address, 2> strong, weak;
    };
    for (const auto& expected : {Expected{group.owner, {a, b}, {0, b}},
                                 Expected{group.a, {a, 0}, {0, b}},
                                 Expected{group.b, {a, owner}, {0, 0}}}) {
        const Object* obj = heap.get(heap.address(expected.id));
        if (!obj) {
            ++report.live_lost;
            continue;
        }
        report.graph_errors += obj->payload != payload_for(expected.id) ||
                               obj->strong != expected.strong || obj->weak != expected.weak;
        for (Address weak : obj->weak) {
            report.dangling_weak += weak != 0 && heap.get(weak) == nullptr;
        }
        if (digest) {
            report.checksum ^= obj->payload;
            report.checksum *= 1099511628211ULL;
        }
    }
    report.graph_errors += !heap.is_root(owner);
}

double peak_mib() {
    struct rusage usage {};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot read peak RSS");
#if defined(__APPLE__)
    return double(usage.ru_maxrss) / (1024 * 1024);
#else
    return double(usage.ru_maxrss) / 1024;
#endif
}

int bench() {
    const auto start = std::chrono::steady_clock::now();
    constexpr Id groups = 5000;
    constexpr Id rounds = 10;
    Heap heap;
    Report report;

    const auto write = [&](Id from, Slot field, Id to) {
        heap.set(heap.address(from), field, heap.address(to));
        ++report.writes;
    };
    const auto each_group = [&](Id round, auto visit) {
        for (Id index = 0; index < groups; ++index) visit(Group(1 + (round * groups + index) * 6));
    };
    for (Id round = 0; round < rounds; ++round) {
        each_group(round, [&](const Group& g) {
            for (Id id = g.dead_a; id <= g.b; ++id) {
                heap.create(id, id == g.owner, payload_for(id));
                ++report.allocations;
            }
            heap.root_add(heap.address(g.owner));
            write(g.owner, Slot::S0, g.a);
            write(g.owner, Slot::S1, 0);
            write(g.owner, Slot::W0, g.observer_target);
            write(g.owner, Slot::W1, g.b);
            write(g.a, Slot::S0, g.a);
            write(g.a, Slot::S1, g.b);
            write(g.a, Slot::W0, g.dead_a);
            write(g.a, Slot::W1, g.b);
            write(g.b, Slot::S0, g.a);
            write(g.b, Slot::S1, g.owner);
            write(g.b, Slot::W0, g.dead_b);
            write(g.dead_a, Slot::S0, g.dead_b);
            write(g.dead_a, Slot::S1, g.dead_a);
            write(g.dead_b, Slot::S0, g.dead_a);
            write(g.dead_b, Slot::S1, g.dead_b);
            write(g.observer_target, Slot::S0, g.observer_target);
        });

        heap.begin(Mode::Minor);
        // A small slice leaves work pending as the owner of each edge changes.
        heap.step(1);
        each_group(round, [&](const Group& g) {
            write(g.owner, Slot::S1, g.b);
            if (heap.address(g.a)) write(g.a, Slot::S1, 0);
            else write(g.owner, Slot::S0, 0);
            heap.step(1);
        });
        heap.step(std::numeric_limits<uint64_t>::max());
        ++report.minor_cycles;
        each_group(round, [&](const Group& g) { verify_group(heap, g, report, false); });

        each_group(round, [&](const Group& g) { write(g.owner, Slot::S1, 0); });
        heap.begin(Mode::Full);
        heap.step(1);
        each_group(round, [&](const Group& g) {
            write(g.owner, Slot::S1, g.b);
            heap.step(1);
        });
        heap.step(std::numeric_limits<uint64_t>::max());
        ++report.full_cycles;
        each_group(round, [&](const Group& g) { verify_group(heap, g, report, false); });

        heap.compact();
        ++report.compactions;
        report.fragmentation = std::max(report.fragmentation, heap.fragmentation());
        each_group(round, [&](const Group& g) { verify_group(heap, g, report, true); });

        each_group(round, [&](const Group& g) { heap.root_del(heap.address(g.owner)); });
        heap.collect(Mode::Full);
        ++report.full_cycles;
        report.dead_leaked += heap.live();
    }

    const double elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    std::cout << "{\"allocations\":" << report.allocations << ",\"writes\":" << report.writes
              << ",\"full_cycles\":" << report.full_cycles << ",\"minor_cycles\":" << report.minor_cycles
              << ",\"compactions\":" << report.compactions << ",\"live_lost\":" << report.live_lost
              << ",\"dead_leaked\":" << report.dead_leaked << ",\"dangling_weak\":" << report.dangling_weak
              << ",\"graph_errors\":" << report.graph_errors << ",\"checksum\":" << report.checksum
              << ",\"fragmentation\":" << report.fragmentation << ",\"seconds\":"
              << std::setprecision(9) << elapsed << ",\"peak_rss_mib\":" << peak_mib() << "}\n";
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") return run_trace(argv[2]);
        if (argc == 2 && std::string_view(argv[1]) == "bench") return bench();
        std::cerr << "usage: tricolorgc run <trace.txt> | tricolorgc bench\n";
        return 2;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
