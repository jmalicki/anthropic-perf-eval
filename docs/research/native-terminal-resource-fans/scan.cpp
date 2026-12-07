#include <algorithm>
#include <functional>
#include <iostream>
#include <limits>
#include <map>
#include <queue>
#include <tuple>
#include <utility>
#include <vector>

using Int = long long;
using Edge = std::pair<int, Int>;
using Graph = std::vector<std::vector<Edge>>;
constexpr Int INF = std::numeric_limits<Int>::max() / 4;

// Costs are incumbent slacks. They are nonnegative even for negative lags
// and telescope along a path, so shortest costs recover strongest lags.
std::vector<Int> shortest(const Graph& graph, int start) {
    std::vector<Int> distance(graph.size(), INF);
    std::priority_queue<std::pair<Int, int>, std::vector<std::pair<Int, int>>,
                        std::greater<>> queue;
    queue.emplace(0, start);
    distance[start] = 0;
    while (!queue.empty()) {
        const auto [cost, clock] = queue.top();
        queue.pop();
        if (distance[clock] != cost) continue;
        for (const auto& [next, slack] : graph[clock]) {
            const Int candidate = cost + slack;
            if (candidate < distance[next]) {
                distance[next] = candidate;
                queue.emplace(candidate, next);
            }
        }
    }
    return distance;
}

struct Job {
    int clock;
    Int tail;
};

struct Fan {
    Int lag;
    int engine = -1;
    Int delay = 0;
    Int tail = 0;
    int count = 0;
};

Fan scan(const std::vector<std::pair<Int, Int>>& windows, int cap,
         int engine, Fan best) {
    if (windows.size() <= static_cast<unsigned>(cap)) return best;

    std::vector<std::pair<Int, Int>> descending = windows;
    std::sort(descending.rbegin(), descending.rend());
    std::map<Int, int, std::greater<>> tails;
    for (auto first = descending.begin(); first != descending.end();) {
        const Int delay = first->first;
        auto next = first;
        while (next != descending.end() && next->first == delay) {
            ++tails[next->second];
            ++next;
        }
        if (delay + tails.begin()->first + (next - descending.begin() - 1) / cap > best.lag) {
            int count = 0;
            for (const auto& [tail, copies] : tails) {
                count += copies;
                const Int lag = delay + tail + (count - 1) / cap;
                if (lag > best.lag) best = {lag, engine, delay, tail, count};
            }
        }
        first = next;
    }
    return best;
}

int main() {
    std::ios::sync_with_stdio(false);
    int n, goal, edge_count, engines, requested, detailed;
    std::cin >> n >> goal >> edge_count >> engines >> requested >> detailed;
    if (!std::cin) return 1;
    std::vector<Int> hint(n);
    for (auto& value : hint) std::cin >> value;
    Graph forward(n), reverse(n);
    for (int i = 0; i < edge_count; ++i) {
        int p, q;
        Int lag;
        std::cin >> p >> q >> lag;
        const Int slack = hint[q] - hint[p] - lag;
        if (slack < 0) return 2;
        forward[p].emplace_back(q, slack);
        reverse[q].emplace_back(p, slack);
    }
    const auto terminal_distance = shortest(reverse, goal);
    for (auto& edges : forward) {
        edges.erase(std::remove_if(edges.begin(), edges.end(), [&](const Edge& edge) {
            return terminal_distance[edge.first] == INF;
        }), edges.end());
    }

    std::vector<std::vector<Job>> mandatory(engines);
    std::vector<int> capacities(engines);
    for (int e = 0; e < engines; ++e) {
        int count;
        std::cin >> capacities[e] >> count;
        for (int j = 0; j < count; ++j) {
            int clock;
            std::cin >> clock;
            if (terminal_distance[clock] != INF) {
                mandatory[e].push_back({clock, hint[goal] - hint[clock] - terminal_distance[clock]});
            }
        }
        std::cout << mandatory[e].size() << (e + 1 == engines ? '\n' : ' ');
    }

    for (int i = 0; i < requested; ++i) {
        int x;
        std::cin >> x;
        if (terminal_distance[x] == INF) continue;
        const Int direct = hint[goal] - hint[x] - terminal_distance[x];
        const auto distance = shortest(forward, x);
        Fan best{direct};
        for (int e = 0; e < engines; ++e) {
            std::vector<std::pair<Int, Int>> windows;
            for (const auto& job : mandatory[e]) {
                if (distance[job.clock] == INF) continue;
                windows.emplace_back(hint[job.clock] - hint[x] - distance[job.clock], job.tail);
            }
            best = scan(windows, capacities[e], e, best);
        }
        if (best.lag > hint[goal] - hint[x]) return 3;
        std::cout << x << ' ' << direct << ' ' << best.lag << ' ' << best.engine << ' '
                  << best.delay << ' ' << best.tail << ' ' << best.count;
        if (detailed && best.engine >= 0) {
            for (const auto& job : mandatory[best.engine]) {
                if (distance[job.clock] == INF) continue;
                const Int delay = hint[job.clock] - hint[x] - distance[job.clock];
                if (delay >= best.delay && job.tail >= best.tail)
                    std::cout << ' ' << job.clock << ' ' << delay << ' ' << job.tail;
            }
        }
        std::cout << '\n';
    }
    return !std::cin;
}
