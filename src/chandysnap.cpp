#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <deque>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <limits>
#include <map>
#include <optional>
#include <queue>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/resource.h>
#include <system_error>
#include <tuple>
#include <utility>
#include <vector>

namespace {

using Word = std::uint64_t;
using Resource = std::uint32_t;
constexpr Word TOTAL_BALANCE = 1'000'000'000'000;
constexpr Word MAX_TICK = 1'000'000'000'000;

enum class Kind { transfer, lock, unlock, marker };

struct Message {
    Kind kind;
    Resource resource;
    Word event;
    Word value;  // Amount, claim generation, or audit index.
};

struct Claim {
    int node;
    Word generation;
};

struct Local {
    Word balance = 0;
    std::map<std::pair<int, Resource>, Word> claims;
    std::map<Resource, std::deque<Claim>> locks;
};

struct Link {
    int from;
    int to;
    Word delay;
};

struct Channel {
    Link link;
    Word last_due = 0;
    // Every snapshot whose marker has left this channel's sender but has not
    // yet arrived at the receiver is recording it concurrently. A single slot
    // here would let overlapping audits overwrite each other, losing messages
    // from one cut and re-recording settled messages in another.
    std::vector<std::size_t> recording;
};

struct Delivery {
    Word due;
    Word order;
    int channel;
    Message message;

    bool operator<(const Delivery& other) const {
        return std::tie(due, order) > std::tie(other.due, other.order);
    }
};

struct Snapshot {
    std::string id;
    std::vector<std::optional<Local>> nodes;
    std::vector<std::vector<Message>> in_transit;
    std::size_t remaining;
};

using Graph = std::vector<std::vector<int>>;

// Builds the wait-for graph exactly as it stands at the recorded cut:
// a queued claimant waits on a holder only while *both* generations are still
// live claims of their respective nodes. A release already sent (but still in
// transit) erases the sender's claim immediately, so the dependency disappears
// even though the resource home still displays its stale queue. Matching only
// live, same-cut state prevents historical holds and later waits from being
// stitched into ghost cycles.
Graph waits(const Snapshot& snapshot) {
    const std::size_t count = snapshot.nodes.size();
    Graph graph(count);
    auto live = [&](int node, int home, Resource resource, Word generation) {
        const auto& claims = snapshot.nodes[node]->claims;
        const auto it = claims.find(std::make_pair(home, resource));
        return it != claims.end() && it->second == generation;
    };
    for (int home = 0; home < static_cast<int>(count); ++home) {
        for (const auto& [resource, queue] : snapshot.nodes[home]->locks) {
            const Claim owner = queue.front();
            if (!live(owner.node, home, resource, owner.generation)) {
                continue;
            }
            for (auto it = std::next(queue.begin()); it != queue.end(); ++it) {
                if (live(it->node, home, resource, it->generation)) {
                    graph[it->node].push_back(owner.node);
                }
            }
        }
    }
    for (auto& neighbors : graph) {
        std::sort(neighbors.begin(), neighbors.end());
        neighbors.erase(std::unique(neighbors.begin(), neighbors.end()), neighbors.end());
    }
    return graph;
}

// Returns the numerically lexicographically smallest simple directed cycle,
// with its smallest node repeated at the end (empty when the cut is acyclic).
// Enumerating start nodes ascending and doing an ordered DFS visits every
// cycle in lexicographic order, so the first closure found is the answer.
std::vector<int> smallest_cycle(const Graph& graph) {
    const int count = static_cast<int>(graph.size());
    std::vector<int> best;
    std::vector<int> path;
    std::vector<int> position(count, -1);
    for (int start = 0; start < count; ++start) {
        if (graph[start].empty()) {
            continue;
        }
        path.clear();
        path.push_back(start);
        position[start] = 0;
        const auto dfs = [&](auto&& self, int node) -> bool {
            for (int next : graph[node]) {
                if (next < start) {
                    continue;  // A cycle's smallest node owns the enumeration.
                }
                if (next == start) {
                    path.push_back(start);
                    if (best.empty() || path < best) {
                        best = path;
                    }
                    path.pop_back();
                    return true;
                }
                if (position[next] != -1) {
                    continue;  // Chord into an interior node of this path.
                }
                position[next] = static_cast<int>(path.size());
                path.push_back(next);
                const bool closed = self(self, next);
                path.pop_back();
                position[next] = -1;
                if (closed && best.size() == 2) {
                    return true;  // [start, start] cannot be beaten later.
                }
            }
            return false;
        };
        dfs(dfs, start);
        position[start] = -1;
        if (best.size() == 2) {
            break;  // Self-loop at the smallest possible start node.
        }
    }
    return best;
}

class Cluster {
public:
    Cluster(int count, std::vector<Link> links)
        : nodes(count), outgoing(count), incoming(count),
          channel_id(count, std::vector<int>(count, -1)) {
        std::sort(links.begin(), links.end(), [](const Link& a, const Link& b) {
            return std::tie(a.from, a.to) < std::tie(b.from, b.to);
        });
        for (Link link : links) {
            if (channel_id[link.from][link.to] != -1) {
                throw std::runtime_error("duplicate link");
            }
            const int id = static_cast<int>(channels.size());
            channel_id[link.from][link.to] = id;
            channels.push_back({link, 0, {}});
            outgoing[link.from].push_back(id);
            incoming[link.to].push_back(id);
        }
        if (!connected(outgoing, true) || !connected(incoming, false)) {
            throw std::runtime_error("cluster is not strongly connected");
        }
        for (int node = 0; node < count; ++node) {
            nodes[node].balance = TOTAL_BALANCE / count +
                                  (static_cast<Word>(node) < TOTAL_BALANCE % count);
        }
    }

    void advance(Word to) {
        while (!mail.empty() && mail.top().due <= to) {
            const Delivery delivery = mail.top();
            mail.pop();
            now = delivery.due;
            receive(delivery);
        }
        now = to;
    }

    void transfer(int from, int to, Word amount, Word delay, Word event) {
        const int id = route(from, to);
        if (nodes[from].balance < amount) {
            ++rejected;
            return;
        }
        nodes[from].balance -= amount;
        send(id, {Kind::transfer, 0, event, amount}, delay);
    }

    void change_claim(Kind kind, int node, int home, Resource resource, Word event) {
        const int id = node == home ? -1 : route(node, home);
        auto& claims = nodes[node].claims;
        const auto key = std::make_pair(home, resource);
        Word generation = event;
        if (kind == Kind::lock) {
            if (!claims.emplace(key, event).second) {
                return;
            }
        } else {
            const auto it = claims.find(key);
            if (it == claims.end()) {
                return;
            }
            generation = it->second;
            claims.erase(it);
        }
        const Message message{kind, resource, event, generation};
        if (id == -1) {
            apply(node, home, message);
        } else {
            send(id, message);
        }
    }

    void initiate(std::string id, int node) {
        if (!snapshot_ids.insert(id).second) {
            throw std::runtime_error("duplicate snapshot id");
        }
        const std::size_t index = snapshots.size();
        snapshots.push_back({std::move(id), std::vector<std::optional<Local>>(nodes.size()),
                             std::vector<std::vector<Message>>(channels.size()), channels.size()});
        peak_overlap = std::max(peak_overlap, ++active);
        record(index, node, -1);
        if (channels.empty()) {
            --active;
        }
    }

    void drain() {
        while (!mail.empty()) {
            advance(mail.top().due);
        }
        if (active != 0) {
            throw std::logic_error("incomplete snapshot");
        }
    }

    const std::vector<Local>& live_nodes() const { return nodes; }
    const std::vector<Channel>& links() const { return channels; }
    const std::vector<Snapshot>& audits() const { return snapshots; }

    Word rejected = 0;
    Word reordered = 0;
    Word lock_contentions = 0;
    std::size_t peak_overlap = 0;

private:
    bool connected(const std::vector<std::vector<int>>& edges, bool forward) const {
        std::vector<bool> seen(nodes.size());
        std::vector<int> work{0};
        seen[0] = true;
        for (std::size_t i = 0; i < work.size(); ++i) {
            for (int id : edges[work[i]]) {
                const Link& link = channels[id].link;
                const int next = forward ? link.to : link.from;
                if (!seen[next]) {
                    seen[next] = true;
                    work.push_back(next);
                }
            }
        }
        return work.size() == nodes.size();
    }

    int route(int from, int to) const {
        const int id = channel_id[from][to];
        if (id == -1) {
            throw std::runtime_error("missing directed link");
        }
        return id;
    }

    void send(int id, Message message, Word delay = 0) {
        Channel& channel = channels[id];
        const Word due = now + (delay ? delay : channel.link.delay);
        channel.last_due = std::max(channel.last_due, due);
        mail.push({channel.last_due, ++send_order, id, message});
    }

    void record(std::size_t index, int node, int first) {
        Snapshot& snapshot = snapshots[index];
        snapshot.nodes[node] = nodes[node];
        for (int id : incoming[node]) {
            if (id != first) {
                // The cut opens here. FIFO delivery guarantees every message
                // already in flight on this channel reaches the receiver
                // before the marker and is logged on receipt; the marker then
                // closes the cut again, so nothing is missed or double counted.
                channels[id].recording.push_back(index);
            }
        }
        for (int id : outgoing[node]) {
            send(id, {Kind::marker, 0, 0, index});
        }
    }

    void receive(const Delivery& delivery) {
        Channel& channel = channels[delivery.channel];
        const int from = channel.link.from;
        const int to = channel.link.to;
        const Message& message = delivery.message;
        if (message.kind == Kind::marker) {
            const std::size_t index = message.value;
            Snapshot& snapshot = snapshots[index];
            if (!snapshot.nodes[to]) {
                record(index, to, delivery.channel);
            } else {
                // Marker reaching an already recorded receiver closes this
                // channel's cut; each (snapshot, channel) opens at most once.
                auto& open = channel.recording;
                open.erase(std::remove(open.begin(), open.end(), index), open.end());
            }
            if (--snapshot.remaining == 0) {
                --active;
            }
            return;
        }
        // Exactly-once placement: a message is in-transit for precisely the
        // cuts currently spanning this channel. Overlapping audits therefore
        // each keep their own undelivered set and settled funds never reappear
        // in a later round's undelivered list.
        for (std::size_t index : channel.recording) {
            snapshots[index].in_transit[delivery.channel].push_back(message);
        }
        apply(from, to, message);
    }

    void apply(int from, int to, const Message& message) {
        Local& home = nodes[to];
        if (message.kind == Kind::transfer) {
            home.balance += message.value;
            reordered += message.event < latest_transfer;
            latest_transfer = std::max(latest_transfer, message.event);
            return;
        }
        if (message.kind == Kind::lock) {
            auto& queue = home.locks[message.resource];
            lock_contentions += !queue.empty();
            queue.push_back({from, message.value});
            return;
        }
        auto it = home.locks.find(message.resource);
        auto& queue = it->second;
        const auto claim = std::find_if(queue.begin(), queue.end(), [&](Claim candidate) {
            return candidate.node == from && candidate.generation == message.value;
        });
        queue.erase(claim);
        if (queue.empty()) {
            home.locks.erase(it);
        }
    }

    std::vector<Local> nodes;
    std::vector<std::vector<int>> outgoing;
    std::vector<std::vector<int>> incoming;
    std::vector<std::vector<int>> channel_id;
    std::vector<Channel> channels;
    std::priority_queue<Delivery> mail;
    std::set<std::string> snapshot_ids;
    std::vector<Snapshot> snapshots;
    Word now = 0;
    Word send_order = 0;
    Word latest_transfer = 0;
    std::size_t active = 0;
};

Word total(const Snapshot& snapshot) {
    Word sum = 0;
    for (const auto& node : snapshot.nodes) {
        sum += node->balance;
    }
    for (const auto& channel : snapshot.in_transit) {
        for (const Message& message : channel) {
            if (message.kind == Kind::transfer) {
                sum += message.value;
            }
        }
    }
    return sum;
}

template <typename Range, typename Write>
void array(const Range& values, Write write) {
    std::cout << '[';
    bool first = true;
    for (const auto& value : values) {
        if (!first) {
            std::cout << ',';
        }
        first = false;
        write(value);
    }
    std::cout << ']';
}

void write_claim(Claim claim) {
    std::cout << '[' << claim.node << ',' << claim.generation << ']';
}

void write_local(const std::optional<Local>& state) {
    const Local& node = *state;
    std::cout << "{\"balance\":" << node.balance << ",\"claims\":";
    array(node.claims, [](const auto& entry) {
        std::cout << '[' << entry.first.first << ',' << entry.first.second << ',' << entry.second << ']';
    });
    std::cout << ",\"locks\":";
    array(node.locks, [](const auto& entry) {
        std::cout << '[' << entry.first << ',';
        write_claim(entry.second.front());
        std::cout << ',';
        std::cout << '[';
        for (auto it = std::next(entry.second.begin()); it != entry.second.end(); ++it) {
            if (it != std::next(entry.second.begin())) {
                std::cout << ',';
            }
            write_claim(*it);
        }
        std::cout << ']';
        std::cout << ']';
    });
    std::cout << '}';
}

void write_message(const Message& message) {
    if (message.kind == Kind::transfer) {
        std::cout << "[\"XFER\"," << message.event << ',' << message.value << ']';
    } else {
        std::cout << (message.kind == Kind::lock ? "[\"LOCK\"," : "[\"UNLOCK\",")
                  << message.event << ',' << message.resource << ',' << message.value << ']';
    }
}

void write_report(const Cluster& cluster) {
    std::cout << "{\"total_balance\":" << TOTAL_BALANCE << ",\"final_balances\":";
    array(cluster.live_nodes(), [](const Local& node) { std::cout << node.balance; });
    std::cout << ",\"rejected_transfers\":" << cluster.rejected << ",\"snapshots\":";
    array(cluster.audits(), [&](const Snapshot& snapshot) {
        std::cout << "{\"id\":\"" << snapshot.id << "\",\"nodes\":";
        array(snapshot.nodes, write_local);
        std::cout << ",\"in_transit\":[";
        const auto& links = cluster.links();
        for (std::size_t i = 0; i < links.size(); ++i) {
            if (i != 0) {
                std::cout << ',';
            }
            std::cout << "{\"from\":" << links[i].link.from << ",\"to\":" << links[i].link.to
                      << ",\"messages\":";
            array(snapshot.in_transit[i], write_message);
            std::cout << '}';
        }
        std::cout << "],\"total\":" << total(snapshot) << ",\"deadlock\":";
        array(smallest_cycle(waits(snapshot)), [](int node) { std::cout << node; });
        std::cout << '}';
    });
    std::cout << "}\n";
}

Word number(std::string_view token, Word limit) {
    Word value = 0;
    const auto result = std::from_chars(token.data(), token.data() + token.size(), value);
    if (result.ec != std::errc() || result.ptr != token.data() + token.size() || value > limit) {
        throw std::runtime_error("invalid number");
    }
    return value;
}

Word positive(std::string_view token, Word limit) {
    const Word value = number(token, limit);
    if (value == 0) {
        throw std::runtime_error("expected positive number");
    }
    return value;
}

int node_number(std::string_view token, int count) {
    return static_cast<int>(number(token, count - 1));
}

std::vector<std::string> words(std::string line) {
    line.resize(std::min(line.find('#'), line.size()));
    std::istringstream stream(line);
    std::vector<std::string> tokens;
    for (std::string token; stream >> token;) {
        tokens.push_back(std::move(token));
    }
    return tokens;
}

bool valid_id(std::string_view id) {
    return !id.empty() && id.size() <= 48 &&
           id.find_first_not_of("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_-") ==
               std::string_view::npos;
}

void run_file(const char* path) {
    std::ifstream input(path);
    if (!input) {
        throw std::runtime_error("cannot open event file");
    }
    int count = 0;
    std::vector<Link> links;
    std::optional<Cluster> cluster;
    Word event = 0;
    Word previous = 0;
    std::size_t line_number = 0;
    try {
        for (std::string line; std::getline(input, line);) {
            ++line_number;
            const auto tokens = words(std::move(line));
            if (tokens.empty()) {
                continue;
            }
            if (count == 0) {
                if (tokens.size() != 2 || tokens[0] != "NODES") {
                    throw std::runtime_error("expected NODES");
                }
                count = static_cast<int>(positive(tokens[1], 256));
                continue;
            }
            if (!cluster && tokens[0] == "LINK" && tokens.size() == 4) {
                const int from = node_number(tokens[1], count);
                const int to = node_number(tokens[2], count);
                if (from == to) {
                    throw std::runtime_error("self link");
                }
                links.push_back({from, to, positive(tokens[3], MAX_TICK)});
                continue;
            }
            if (!cluster) {
                cluster.emplace(count, std::move(links));
            }
            if (tokens.size() < 4) {
                throw std::runtime_error("invalid event");
            }
            const Word at = number(tokens[0], MAX_TICK);
            if (at < previous) {
                throw std::runtime_error("decreasing event time");
            }
            cluster->advance(at);
            previous = at;
            ++event;
            const auto& command = tokens[1];
            if (command == "INIT_SNAP" && tokens.size() == 4 && valid_id(tokens[2])) {
                cluster->initiate(tokens[2], node_number(tokens[3], count));
                continue;
            }
            if (tokens.size() < 5) {
                throw std::runtime_error("invalid event");
            }
            const int from = node_number(tokens[2], count);
            const int to = node_number(tokens[3], count);
            if (command == "XFER" && (tokens.size() == 5 || tokens.size() == 6)) {
                const Word amount = positive(tokens[4], std::numeric_limits<Word>::max());
                const Word delay = tokens.size() == 6 ? positive(tokens[5], MAX_TICK) : 0;
                cluster->transfer(from, to, amount, delay, event);
            } else if ((command == "LOCK" || command == "UNLOCK") && tokens.size() == 5) {
                const auto resource = static_cast<Resource>(number(tokens[4], std::numeric_limits<Resource>::max()));
                cluster->change_claim(command == "LOCK" ? Kind::lock : Kind::unlock,
                                      from, to, resource, event);
            } else {
                throw std::runtime_error("invalid event");
            }
        }
        if (input.bad() || count == 0) {
            throw std::runtime_error("missing or unreadable input");
        }
        if (!cluster) {
            cluster.emplace(count, std::move(links));
        }
        cluster->drain();
        write_report(*cluster);
    } catch (const std::runtime_error& error) {
        throw std::runtime_error("line " + std::to_string(line_number) + ": " + error.what());
    }
}

struct BenchEvent {
    Word at;
    int from;
    int to;
    Kind kind;
    Resource resource;
    Word value;
};

constexpr int BENCH_NODES = 32;
constexpr int BENCH_TRANSFERS = 120'000;
constexpr int AUDITS_PER_PHASE = 10;
constexpr int BENCH_PHASES = 6;
constexpr int SLOW_FROM = 5;
constexpr int SLOW_TO = 21;
constexpr Resource SLOW_DELAY = 42'000;

std::vector<BenchEvent> bench_events() {
    std::vector<BenchEvent> input;
    input.reserve(BENCH_TRANSFERS + 2'400);
    for (int i = 0; i < BENCH_TRANSFERS; ++i) {
        const int from = (i * 17 + i / 19) % BENCH_NODES;
        const int offset = (i % 3 == 0 ? 1 : (i % 3 == 1 ? 31 : 16));
        const int to = (from + offset) % BENCH_NODES;
        const auto delay = from == SLOW_FROM && to == SLOW_TO
            ? SLOW_DELAY : static_cast<Resource>(300 + (i * 521) % 441);
        input.push_back({static_cast<Word>(i / 3), from, to, Kind::transfer, delay,
                         static_cast<Word>(1 + i * 73 % 997)});
    }
    for (int i = 0; i < 505; ++i) {
        const Word at = i * 79;
        const int home = 2 + i % 14;
        input.push_back({at, home, home, Kind::lock, 100, 0});
        input.push_back({at + 1, home + 16, home, Kind::lock, 100, 0});
        input.push_back({at + 830, home, home, Kind::unlock, 100, 0});
        input.push_back({at + 850, home + 16, home, Kind::unlock, 100, 0});
    }
    for (int phase = 0; phase < BENCH_PHASES; ++phase) {
        const Word at = 300 + phase * 6400;
        input.push_back({at, 0, 1, Kind::lock, 1, 0});
        input.push_back({at, 1, 0, Kind::lock, 2, 0});
        input.push_back({at + 850, 1, 1, Kind::lock, 1, 0});
        input.push_back({at + 850, 0, 0, Kind::lock, 2, 0});
        if (phase % 2 == 0) {
            input.push_back({at + 1199, 0, 1, Kind::unlock, 1, 0});
        }
        for (int j = 0; j < AUDITS_PER_PHASE; ++j) {
            const int node = phase % 2 == 0 ? 1 : j % 2;
            input.push_back({at + 1200 + 11 * j, node, 0, Kind::marker, 0,
                             static_cast<Word>(phase * AUDITS_PER_PHASE + j)});
        }
        input.push_back({at + 5100, 0, 1, Kind::unlock, 1, 0});
        input.push_back({at + 5100, 1, 0, Kind::unlock, 2, 0});
        input.push_back({at + 5100, 1, 1, Kind::unlock, 1, 0});
        input.push_back({at + 5100, 0, 0, Kind::unlock, 2, 0});
    }
    std::stable_sort(input.begin(), input.end(), [](const BenchEvent& a, const BenchEvent& b) {
        return a.at < b.at;
    });
    return input;
}

Word peak_rss_bytes() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) {
        throw std::runtime_error("cannot measure memory");
    }
#ifdef __APPLE__
    return usage.ru_maxrss;
#else
    return static_cast<Word>(usage.ru_maxrss) * 1024;
#endif
}

void bench() {
    const auto started = std::chrono::steady_clock::now();
    std::vector<Link> links;
    for (int from = 0; from < BENCH_NODES; ++from) {
        for (int offset : {1, 16, 31}) {
            const int to = (from + offset) % BENCH_NODES;
            const Word delay = from == SLOW_FROM && to == SLOW_TO
                ? SLOW_DELAY : 140 + (from * 37 + to * 17) % 161;
            links.push_back({from, to, delay});
        }
    }
    Cluster cluster(BENCH_NODES, std::move(links));
    Word ordinal = 0;
    Word lock_inputs = 0;
    for (const BenchEvent& event : bench_events()) {
        cluster.advance(event.at);
        ++ordinal;
        switch (event.kind) {
        case Kind::transfer:
            cluster.transfer(event.from, event.to, event.value, event.resource, ordinal);
            break;
        case Kind::marker:
            cluster.initiate(std::to_string(event.value), event.from);
            break;
        default:
            ++lock_inputs;
            cluster.change_claim(event.kind, event.from, event.to, event.resource, ordinal);
            break;
        }
    }
    cluster.drain();

    Word digest = 14695981039346656037ULL;
    auto mix = [&](Word part) { digest = (digest ^ part) * 1099511628211ULL; };
    std::size_t conserved = 0, ghosts = 0, detected = 0, missed = 0, transit = 0;
    std::size_t index = 0;
    const std::vector<int> expected_cycle{0, 1, 0};
    for (const Snapshot& snapshot : cluster.audits()) {
        const Word sum = total(snapshot);
        conserved += sum == TOTAL_BALANCE;
        const auto cycle = smallest_cycle(waits(snapshot));
        if ((index / AUDITS_PER_PHASE) % 2 == 0) {
            ghosts += !cycle.empty();
        } else {
            detected += cycle == expected_cycle;
            missed += cycle != expected_cycle;
        }
        mix(index++);
        mix(sum);
        for (const auto& node : snapshot.nodes) {
            mix(node->balance);
            mix(node->claims.size());
            for (const auto& [key, generation] : node->claims) {
                mix(key.first);
                mix(key.second);
                mix(generation);
            }
            mix(node->locks.size());
            for (const auto& [resource, queue] : node->locks) {
                mix(resource);
                mix(queue.size());
                for (Claim claim : queue) {
                    mix(claim.node);
                    mix(claim.generation);
                }
            }
        }
        for (const auto& channel : snapshot.in_transit) {
            mix(channel.size());
            transit += channel.size();
            for (Message entry : channel) {
                mix(static_cast<Word>(entry.kind));
                mix(entry.event);
                mix(entry.resource);
                mix(entry.value);
            }
        }
        mix(cycle.size());
        for (int node : cycle) {
            mix(node);
        }
    }
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    std::cout << "{\"nodes\":" << BENCH_NODES << ",\"transfers\":" << BENCH_TRANSFERS
              << ",\"snapshots\":" << index << ",\"conserved\":" << conserved
              << ",\"ghost_deadlocks\":" << ghosts << ",\"true_deadlocks\":" << detected
              << ",\"missed_deadlocks\":" << missed << ",\"rejected_transfers\":" << cluster.rejected
              << ",\"lock_inputs\":" << lock_inputs << ",\"lock_contentions\":" << cluster.lock_contentions
              << ",\"overlap\":" << cluster.peak_overlap << ",\"reordered_transfers\":" << cluster.reordered
              << ",\"transit_messages\":" << transit << ",\"digest\":\"" << std::hex << digest << std::dec
              << "\",\"seconds\":" << std::setprecision(8) << seconds
              << ",\"peak_rss_bytes\":" << peak_rss_bytes() << "}\n";
}

}  // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") {
            run_file(argv[2]);
        } else if (argc == 2 && std::string_view(argv[1]) == "bench") {
            bench();
        } else {
            throw std::runtime_error("usage: chandysnap run <events.txt> | chandysnap bench");
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 2;
    }
}
