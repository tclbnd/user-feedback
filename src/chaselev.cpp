#include <algorithm>
#include <atomic>
#include <charconv>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <exception>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/resource.h>
#include <system_error>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {
using Index = uint32_t;
using Clock = std::chrono::steady_clock;
constexpr Index empty = std::numeric_limits<Index>::max();
constexpr Index task_limit = 1'000'000;
constexpr Index edge_limit = 4'000'000;
constexpr uint64_t stride = 0x9e3779b97f4a7c15ULL;

struct Rejected : std::runtime_error {
    using std::runtime_error::runtime_error;
};

enum class Kind : uint8_t { dependency, fork, control };

struct Task {
    uint64_t value;
    Index id;
    Index work;
};

struct Edge {
    Index to;
    Kind kind;
};

struct Graph {
    std::vector<Task> tasks;
    std::vector<Index> offsets;
    std::vector<Edge> edges;
    std::vector<Index> incoming;
    std::vector<Index> initial_cancels;
    unsigned threads = 8;
    bool trace = false;
};

struct Builder {
    struct Link { Index from; Edge edge; };
    Graph graph;
    std::vector<Link> links;

    void connect(Index from, Index to, Kind kind) {
        if (links.size() == edge_limit) throw Rejected("invalid");
        links.push_back({from, {to, kind}});
    }

    Graph finish() {
        const Index n = graph.tasks.size();
        graph.incoming.resize(n);
        graph.offsets.resize(n + 1);
        std::vector<bool> has_parent(n);
        for (const auto& link : links) {
            const Edge edge = link.edge;
            if (edge.kind == Kind::fork) {
                if (has_parent[edge.to]) throw Rejected("invalid");
                has_parent[edge.to] = true;
            }
            ++graph.incoming[edge.to];
            ++graph.offsets[link.from + 1];
        }
        for (Index id = 0; id < n; ++id) graph.offsets[id + 1] += graph.offsets[id];
        graph.edges.resize(links.size());
        auto cursor = graph.offsets;
        for (const auto& link : links) graph.edges[cursor[link.from]++] = link.edge;
        std::vector<Index> hard_seen(n, empty), control_seen(n, empty);
        for (Index id = 0; id < n; ++id) {
            for (Index i = graph.offsets[id]; i < graph.offsets[id + 1]; ++i) {
                const Edge edge = graph.edges[i];
                auto& seen = edge.kind == Kind::control ? control_seen : hard_seen;
                if (seen[edge.to] == id) throw Rejected("invalid");
                seen[edge.to] = id;
            }
        }

        // Every edge class is a gate, so a cycle anywhere in the complete gate
        // graph (including self-loops and ordering edges) can never settle.
        // Validate before scheduling and report the dedicated cycle error.
        {
            std::vector<Index> indegree = graph.incoming;
            std::vector<Index> ready;
            ready.reserve(n);
            for (Index id = 0; id < n; ++id) {
                if (indegree[id] == 0) ready.push_back(id);
            }
            for (size_t head = 0; head < ready.size(); ++head) {
                const Index from = ready[head];
                for (Index i = graph.offsets[from]; i < graph.offsets[from + 1]; ++i) {
                    const Index to = graph.edges[i].to;
                    if (--indegree[to] == 0) ready.push_back(to);
                }
            }
            if (ready.size() != n) throw Rejected("cycle");
        }

        return std::move(graph);
    }
};

template <typename Number>
Number number(const std::string& token) {
    Number result{};
    const auto* end = token.data() + token.size();
    const auto parsed = std::from_chars(token.data(), end, result);
    if (parsed.ec != std::errc{} || parsed.ptr != end) throw Rejected("invalid");
    return result;
}

Graph parse(const char* filename) {
    std::ifstream input(filename);
    if (!input) throw Rejected("invalid");
    Builder builder;
    std::unordered_map<Index, Index> index;
    std::vector<std::pair<Index, Index>> preconditions;
    std::vector<Builder::Link> directives;
    auto pin = [&](Index id) {
        const auto it = index.find(id);
        if (it == index.end()) throw Rejected("invalid");
        return it->second;
    };
    bool thread_header = false;
    std::string line;
    while (std::getline(input, line)) {
        line.erase(std::min(line.size(), line.find('#')));
        std::istringstream stream(line);
        std::vector<std::string> args;
        for (std::string token; stream >> token;) args.push_back(std::move(token));
        if (args.empty()) continue;
        const auto& op = args[0];
        if (op == "THREADS" && args.size() == 2 && !thread_header) {
            builder.graph.threads = number<unsigned>(args[1]);
            if (builder.graph.threads == 0 || builder.graph.threads > 64) throw Rejected("invalid");
            thread_header = true;
        } else if (op == "TRACE" && args.size() == 1 && !builder.graph.trace) {
            builder.graph.trace = true;
        } else if (op == "TASK" && args.size() >= 4) {
            if (builder.graph.tasks.size() == task_limit) throw Rejected("invalid");
            const Index id = number<Index>(args[1]);
            const Index work = number<Index>(args[3]);
            const Index slot = builder.graph.tasks.size();
            if (work > 1'000'000 || !index.emplace(id, slot).second) throw Rejected("invalid");
            builder.graph.tasks.push_back({number<uint64_t>(args[2]), id, work});
            for (size_t i = 4; i < args.size(); ++i) {
                if (preconditions.size() == edge_limit) throw Rejected("invalid");
                preconditions.emplace_back(number<Index>(args[i]), slot);
            }
        } else if (op == "CANCEL" && args.size() == 2) {
            builder.graph.initial_cancels.push_back(number<Index>(args[1]));
        } else if ((op == "FORK" && args.size() == 3) || (op == "CANCEL" && args.size() >= 3)) {
            const Index from = number<Index>(args[1]);
            const Kind kind = op == "FORK" ? Kind::fork : Kind::control;
            for (size_t i = 2; i < args.size(); ++i) {
                if (directives.size() == edge_limit) throw Rejected("invalid");
                directives.push_back({from, {number<Index>(args[i]), kind}});
            }
        } else {
            throw Rejected("invalid");
        }
    }
    if (input.bad()) throw Rejected("invalid");
    for (const auto& pair : preconditions) builder.connect(pin(pair.first), pair.second, Kind::dependency);
    for (const auto& link : directives) builder.connect(pin(link.from), pin(link.edge.to), link.edge.kind);
    for (auto& id : builder.graph.initial_cancels) id = pin(id);
    return builder.finish();
}

uint64_t mix(uint64_t value) {
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

uint64_t contribute(const Task& task) {
    uint64_t value = mix(task.value ^ (task.id * stride));
    for (Index i = 0; i < task.work; ++i) value = mix(value + stride);
    return value;
}

// Growable work-stealing deque. The owner pushes and pops at the newest end
// (LIFO); idle workers steal the oldest item from the front. Every operation is
// atomic with respect to the queue mutex, so the last item can never be claimed
// by both the owner pop and a concurrent steal. Growth copies the live ring into
// a larger power-of-two storage and counts the growth.
class Deque {
    std::mutex mutex_;
    std::unique_ptr<Index[]> slots_ = std::make_unique<Index[]>(8);
    Index capacity_ = 8;
    Index head_ = 0;  // physical slot of the oldest live item
    Index count_ = 0; // number of live items

    void grow_locked() {
        const Index next_capacity = capacity_ * 2;
        auto next = std::make_unique<Index[]>(next_capacity);
        const Index mask = capacity_ - 1;
        for (Index i = 0; i < count_; ++i) next[i] = slots_[(head_ + i) & mask];
        slots_ = std::move(next);
        capacity_ = next_capacity;
        head_ = 0;
        ++grows;
    }

public:
    unsigned grows = 0;

    void push(Index job) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (count_ == capacity_) grow_locked();
        slots_[(head_ + count_) & (capacity_ - 1)] = job;
        ++count_;
    }

    Index pop() {
        std::lock_guard<std::mutex> lock(mutex_);
        if (count_ == 0) return empty;
        --count_;
        return slots_[(head_ + count_) & (capacity_ - 1)];
    }

    Index steal() {
        std::lock_guard<std::mutex> lock(mutex_);
        if (count_ == 0) return empty;
        const Index job = slots_[head_];
        head_ = (head_ + 1) & (capacity_ - 1);
        --count_;
        return job;
    }
};

enum State : uint8_t { pending, running, succeeded, cancelled };

struct Entry {
    std::atomic<Index> waiting{0};
    std::atomic<Index> claims{0};
    std::atomic<State> state{pending};
};

struct Trace {
    Index start;
    Index finish;
    Index worker;
};

struct alignas(64) Worker {
    Deque deque;
    std::vector<Index> cancellations;
    uint64_t digest = 0;
    Index executed = 0;
    Index steals = 0;
};

struct Result {
    Index executed = 0;
    Index cancelled = 0;
    Index missing = 0;
    Index duplicate = 0;
    Index forked = 0;
    Index steals = 0;
    Index grows = 0;
    Index workers = 0;
    Index mismatched = 0;
    uint64_t digest = 0;
    std::vector<Trace> traces;
};

class Scheduler {
    const Graph& graph_;
    std::unique_ptr<Worker[]> workers_;
    std::unique_ptr<Entry[]> entries_;
    std::vector<Trace> traces_;
    std::atomic<Index> tick_{0};
    std::atomic<Index> remaining_;
    std::atomic<unsigned> sleepers_{0};
    std::atomic<bool> stopping_{false};
    std::mutex wait_mutex_;
    std::condition_variable work_available_;
    uint64_t generation_ = 0;
    std::exception_ptr failure_;

    void wake(bool force = false) {
        // A sleeper registers itself before rescanning, so skipping the broadcast
        // when nobody is parked cannot lose a wakeup: the registering worker
        // rescans the queues under wait_mutex_ and the publisher's push is already
        // visible by the time its notification path runs.
        if (!force && sleepers_.load(std::memory_order_seq_cst) == 0) return;
        {
            std::lock_guard<std::mutex> lock(wait_mutex_);
            ++generation_;
        }
        work_available_.notify_all();
    }

    bool finished() const {
        return remaining_.load(std::memory_order_acquire) == 0 ||
               stopping_.load(std::memory_order_acquire);
    }

    // Claim the pending -> cancelled transition exactly once. The terminal
    // remaining count is decremented here, at the single transition point.
    bool request_cancel(Index id, Worker& worker) {
        Entry& entry = entries_[id];
        State expected = State::pending;
        if (!entry.state.compare_exchange_strong(expected, State::cancelled,
                                                std::memory_order_acq_rel,
                                                std::memory_order_acquire)) {
            return false;
        }
        remaining_.fetch_sub(1, std::memory_order_acq_rel);
        worker.cancellations.push_back(id);
        return true;
    }

    // Release one incoming gate. The decrement that clears the last gate publishes
    // a still-pending task into the releasing worker's own deque.
    bool release_gate(Index id, unsigned self, bool publish = true) {
        Entry& entry = entries_[id];
        if (entry.waiting.fetch_sub(1, std::memory_order_acq_rel) != 1) return false;
        if (publish && entry.state.load(std::memory_order_acquire) == State::pending) {
            workers_[self].deque.push(id);
            return true;
        }
        return false;
    }

    // Drain the cancellation worklist affined to one worker. Each cancelled task
    // settles its outgoing edges exactly once:
    //  - hard gates are crossed by cancellation: the successor is cancelled first
    //    and the gate is released afterwards, so a final gate release can never
    //    enqueue an already-cancelled task;
    //  - ordering gates of a cancelled controller are merely released (the
    //    controller skips its cancel action).
    bool drain_cancellations(unsigned self, bool publish) {
        Worker& worker = workers_[self];
        auto& jobs = worker.cancellations;
        bool queued = false;
        for (size_t i = 0; i < jobs.size(); ++i) {
            const Index id = jobs[i];
            for (Index e = graph_.offsets[id]; e < graph_.offsets[id + 1]; ++e) {
                const Edge edge = graph_.edges[e];
                if (edge.kind == Kind::control) {
                    queued |= release_gate(edge.to, self, publish);
                } else {
                    request_cancel(edge.to, worker);
                    queued |= release_gate(edge.to, self, publish);
                }
            }
        }
        jobs.clear();
        return queued;
    }

    void execute(Index id, unsigned self) {
        Worker& worker = workers_[self];
        Entry& entry = entries_[id];
        entry.claims.fetch_add(1, std::memory_order_relaxed);

        // The state CAS is the single execution claim. Only its winner does the
        // work and contributes to the digest, so duplicate deliveries and stale
        // cancelled jobs can never duplicate a contribution.
        State expected = State::pending;
        if (!entry.state.compare_exchange_strong(expected, State::running,
                                                std::memory_order_acq_rel,
                                                std::memory_order_acquire)) {
            return;
        }

        if (graph_.trace) {
            traces_[id].start = tick_.fetch_add(1, std::memory_order_relaxed);
            traces_[id].worker = self;
        }
        worker.digest += contribute(graph_.tasks[id]);
        ++worker.executed;

        const Index begin = graph_.offsets[id];
        const Index end = graph_.offsets[id + 1];

        // A successful controller performs its cancel actions before any of its
        // gates are released.
        for (Index i = begin; i < end; ++i) {
            const Edge& edge = graph_.edges[i];
            if (edge.kind == Kind::control) request_cancel(edge.to, worker);
        }

        // Settle the whole cancellation closure, crossing every hard gate.
        bool queued = drain_cancellations(self, true);

        if (graph_.trace) traces_[id].finish = tick_.fetch_add(1, std::memory_order_relaxed);
        entry.state.store(State::succeeded, std::memory_order_release);
        if (remaining_.fetch_sub(1, std::memory_order_acq_rel) == 1) wake(true);

        // A successful task releases all of its own gates afterwards: ordering
        // gates follow the cancel action; hard gates issue their children.
        for (Index i = begin; i < end; ++i) {
            const Edge& edge = graph_.edges[i];
            queued |= release_gate(edge.to, self);
        }
        if (queued) wake();
    }

    Index find(unsigned self) {
        auto& worker = workers_[self];
        if (const Index job = worker.deque.pop(); job != empty) return job;
        for (unsigned distance = 1; distance < graph_.threads; ++distance) {
            const auto victim = (self + distance) % graph_.threads;
            if (const Index job = workers_[victim].deque.steal(); job != empty) {
                ++worker.steals;
                return job;
            }
        }
        return empty;
    }

    Index park(unsigned self) {
        std::unique_lock<std::mutex> lock(wait_mutex_);
        sleepers_.fetch_add(1, std::memory_order_seq_cst);
        // Register before scanning so a concurrent publisher either wakes us
        // after we release the mutex or has already made its work visible.
        const auto job = find(self);
        const auto generation = generation_;
        if (job == empty) {
            work_available_.wait(lock, [&] {
                return finished() || generation_ != generation;
            });
        }
        sleepers_.fetch_sub(1, std::memory_order_seq_cst);
        return job;
    }

    void loop(unsigned self) {
        while (!finished()) {
            Index job = find(self);
            if (job == empty) job = park(self);
            if (job != empty) execute(job, self);
        }
    }

public:
    explicit Scheduler(const Graph& graph)
        : graph_(graph), workers_(new Worker[graph.threads]),
          entries_(new Entry[graph.tasks.size()]), traces_(graph.trace ? graph.tasks.size() : 0),
          remaining_(graph.tasks.size()) {
        for (size_t i = 0; i < graph.tasks.size(); ++i) {
            entries_[i].waiting.store(graph.incoming[i], std::memory_order_relaxed);
        }
    }

    template <typename Expected>
    Result run(Expected should_cancel) {
        auto& first = workers_[0];

        // Pre-start cancellations and their full closure settle on worker zero
        // before the pool is launched; gate releases only count down here, the
        // declaration-order scan below publishes the initial ready set.
        for (Index id : graph_.initial_cancels) request_cancel(id, first);
        drain_cancellations(0, false);

        for (Index id = 0; id < graph_.tasks.size(); ++id) {
            if (entries_[id].waiting.load(std::memory_order_relaxed) == 0 &&
                entries_[id].state.load(std::memory_order_relaxed) == State::pending) {
                first.deque.push(id);
            }
        }

        std::vector<std::thread> threads;
        threads.reserve(graph_.threads);
        bool launched = false;
        try {
            for (unsigned i = 0; i < graph_.threads; ++i) {
                if (finished()) break;
                threads.emplace_back([this, i, &launched] {
                    try {
                        {
                            std::unique_lock<std::mutex> lock(wait_mutex_);
                            work_available_.wait(lock, [&] { return launched || stopping_.load(); });
                        }
                        loop(i);
                    } catch (...) {
                        {
                            std::lock_guard<std::mutex> lock(wait_mutex_);
                            if (!failure_) failure_ = std::current_exception();
                        }
                        stopping_.store(true, std::memory_order_release);
                        wake(true);
                    }
                });
            }
        } catch (...) {
            stopping_.store(true, std::memory_order_release);
            wake(true);
            for (auto& thread : threads) thread.join();
            throw;
        }
        {
            std::lock_guard<std::mutex> lock(wait_mutex_);
            launched = true;
        }
        work_available_.notify_all();
        for (auto& thread : threads) thread.join();
        if (failure_) std::rethrow_exception(failure_);

        Result result;
        result.traces = std::move(traces_);
        for (Index id = 0; id < graph_.tasks.size(); ++id) {
            const auto state = entries_[id].state.load(std::memory_order_relaxed);
            const auto claims = entries_[id].claims.load(std::memory_order_relaxed);
            result.executed += state == State::succeeded;
            result.cancelled += state == State::cancelled;
            result.missing += state != State::succeeded && state != State::cancelled;
            if (state == State::succeeded && claims == 0) ++result.missing;
            if (claims > 1) result.duplicate += claims - 1;
            const int expected = should_cancel(id);
            if (expected >= 0 &&
                (state != (expected ? State::cancelled : State::succeeded) ||
                 claims != (expected ? 0u : 1u))) {
                ++result.mismatched;
            }
            if (state == State::succeeded) {
                for (Index e = graph_.offsets[id]; e < graph_.offsets[id + 1]; ++e) {
                    const Edge edge = graph_.edges[e];
                    if (edge.kind == Kind::fork &&
                        entries_[edge.to].state.load(std::memory_order_relaxed) == State::succeeded) {
                        ++result.forked;
                    }
                }
            }
        }
        for (unsigned i = 0; i < graph_.threads; ++i) {
            result.digest += workers_[i].digest;
            result.steals += workers_[i].steals;
            result.grows += workers_[i].deque.grows;
            result.workers += workers_[i].executed != 0;
        }
        return result;
    }
};

constexpr Index bench_tasks = 300'000;
constexpr Index last_gate = 256;
constexpr Index controller = last_gate + 1;
constexpr Index branch_start = controller + 1;

bool bench_cancel_group(Index group) {
    return group >= (last_gate - 1) * 8 && group % 97 == 0;
}

Graph benchmark() {
    Builder builder;
    builder.graph.tasks.reserve(bench_tasks);
    builder.links.reserve(bench_tasks * 5 / 4 + 1024);
    for (Index id = 0; id < bench_tasks; ++id) {
        Index work = 1;
        if (id == controller) work = 12'000;
        else if (id >= branch_start && id % 8191 < 3) work = 768;
        builder.graph.tasks.push_back({id * 31ULL + 17, id, work});
    }
    for (Index gate = 1; gate <= last_gate; ++gate) builder.connect(gate - 1, gate, Kind::fork);
    builder.connect(last_gate, controller, Kind::fork);
    for (Index a = branch_start, group = 0; a < bench_tasks; a += 4, ++group) {
        const Index gate = std::min(last_gate, 1 + group / 8);
        builder.connect(gate, a, Kind::fork);
        if (bench_cancel_group(group)) builder.connect(controller, a, Kind::control);
        if (a + 1 < bench_tasks) builder.connect(gate, a + 1, Kind::fork);
        if (a + 2 < bench_tasks) {
            builder.connect(a, a + 2, Kind::dependency);
            builder.connect(a + 1, a + 2, Kind::dependency);
        }
        if (a + 3 < bench_tasks) builder.connect(a + 2, a + 3, Kind::dependency);
    }
    return builder.finish();
}

int bench_expected(Index id) {
    if (id < branch_start) return false;
    const Index slot = id - branch_start;
    return bench_cancel_group(slot / 4) && slot % 4 != 1;
}

uint64_t peak_rss_bytes() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage");
#ifdef __APPLE__
    return usage.ru_maxrss;
#else
    return uint64_t(usage.ru_maxrss) * 1024;
#endif
}

void print_digest(uint64_t digest) {
    std::cout << '"' << std::hex << std::setw(16) << std::setfill('0') << digest << std::dec << '"';
}

void print(const Graph& graph, const Result& result, double seconds, const Result* repeat) {
    std::cout << "{\"threads\":" << graph.threads << ",\"tasks\":" << graph.tasks.size()
              << ",\"executed\":" << result.executed << ",\"cancelled\":" << result.cancelled
              << ",\"missing\":" << result.missing << ",\"duplicate\":" << result.duplicate
              << ",\"forked\":" << result.forked << ",\"steals\":" << result.steals
              << ",\"grows\":" << result.grows << ",\"workers\":" << result.workers << ",\"digest\":";
    print_digest(result.digest);
    if (repeat) {
        const bool stable = result.digest == repeat->digest && result.executed == repeat->executed &&
                            result.cancelled == repeat->cancelled && result.mismatched == 0 &&
                            repeat->mismatched == 0 && result.missing == 0 && repeat->missing == 0 &&
                            result.duplicate == 0 && repeat->duplicate == 0;
        std::cout << ",\"stable\":" << (stable ? "true" : "false") << ",\"repeat_digest\":";
        print_digest(repeat->digest);
        std::cout << ",\"mismatched\":" << result.mismatched + repeat->mismatched;
    }
    std::cout << ",\"seconds\":" << std::setprecision(9) << seconds
              << ",\"peak_rss_bytes\":" << peak_rss_bytes();
    if (graph.trace) {
        std::cout << ",\"trace\":[";
        const char* sep = "";
        for (Index i = 0; i < graph.tasks.size(); ++i) {
            const auto& event = result.traces[i];
            if (event.finish == 0) continue;
            std::cout << sep << '[' << graph.tasks[i].id << ',' << event.start << ','
                      << event.finish << ',' << event.worker << ']';
            sep = ",";
        }
        std::cout << ']';
    }
    std::cout << "}\n";
}
}  // namespace

int main(int argc, char** argv) {
    const auto start = Clock::now();
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") {
            const auto graph = parse(argv[2]);
            const auto result = Scheduler(graph).run([](Index) { return -1; });
            print(graph, result, std::chrono::duration<double>(Clock::now() - start).count(), nullptr);
        } else if (argc == 2 && std::string_view(argv[1]) == "bench") {
            const auto graph = benchmark();
            const auto result = Scheduler(graph).run(bench_expected);
            const auto repeat = Scheduler(graph).run(bench_expected);
            print(graph, result, std::chrono::duration<double>(Clock::now() - start).count(), &repeat);
        } else {
            throw Rejected("invalid");
        }
    } catch (const Rejected& error) {
        std::cout << "{\"error\":\"" << error.what() << "\"}\n";
        return 2;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
    return 0;
}
