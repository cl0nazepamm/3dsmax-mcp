#include "mcp_bridge/scene_report.h"
#include "mcp_bridge/core_bridge.h"
#include "mcp_bridge/handler_helpers.h"
#include "mcp_bridge/host_api.h"

#include <algorithm>
#include <map>
#include <string>
#include <vector>

using json = nlohmann::json;

namespace SceneReport {
namespace {

// In the order of the kMcpChange* bits.
constexpr const char* kWhat[] = {"added",  "deleted", "name",  "transform",  "geometry", "modifiers", "material",
                                 "parent", "layer",   "group", "visibility", "frozen",   "properties"};
static_assert(std::size(kWhat) == kMcpChangeKinds);

struct Change {
    unsigned long long handle;
    unsigned kinds;
    std::string name;
};

struct Changes {
    bool complete;
    std::vector<Change> nodes;  // oldest node first
    json other;                 // edits no node reports
};

json What(unsigned kinds) {
    json what = json::array();
    for (int kind = 0; kind < kMcpChangeKinds; ++kind)
        if (kinds & (1u << kind)) what.push_back(kWhat[kind]);
    return what;
}

// The net change: a node that came and went is none, a new one is only "added".
Changes Read(unsigned long long since) {
    const json report = McpHost::SceneChanges::Since(since);
    Changes changes{report["complete"].get<bool>(), {}, json::array()};
    for (const json& row : report["nodes"]) {
        Change change{row[0].get<unsigned long long>(), row[1].get<unsigned>(), {}};
        const bool isNew = (change.kinds & kMcpChangeAdded) != 0;
        if (INode* node = HandlerHelpers::FindNodeByHandle(change.handle)) {
            change.kinds = isNew ? kMcpChangeAdded : change.kinds & ~kMcpChangeDeleted;
            change.name = HandlerHelpers::WideToUtf8(node->GetName());
        } else {
            if (isNew) continue;
            change.kinds = kMcpChangeDeleted;
            if (row.size() > 2) change.name = row[2].get<std::string>();
        }
        if (change.kinds) changes.nodes.push_back(std::move(change));
    }
    std::sort(changes.nodes.begin(), changes.nodes.end(),
              [](const Change& a, const Change& b) { return a.handle < b.handle; });
    for (const json& note : report["notes"]) {
        json entry = note["details"];
        entry["what"] = note["type"];
        changes.other.push_back(std::move(entry));
    }
    return changes;
}

// What both reports begin with.
json Begin(const Changes& changes) {
    if (!changes.complete)
        return {{"unchanged", false},
                {"incomplete", true},
                {"next", "The scene was replaced since then (new, open, reset, fetch), more changed than is kept, or "
                         "the count is from another 3ds Max session. Read again what you need and go on from "
                         "sceneSeq."}};
    json out = {{"unchanged", changes.nodes.empty() && changes.other.empty()}};
    if (!changes.other.empty()) out["other"] = changes.other;
    return out;
}

// A deleted node nobody can name any more goes by its handle.
std::string Called(const Change& change) {
    return change.name.empty() ? "#" + std::to_string(change.handle) : change.name;
}

}  // namespace

json Groups(unsigned long long since, size_t limit) {
    const Changes changes = Read(since);
    json out = Begin(changes);
    if (!changes.complete || changes.nodes.empty()) return out;

    std::map<unsigned, std::vector<const Change*>> byKinds;
    for (const Change& change : changes.nodes) byKinds[change.kinds].push_back(&change);
    std::vector<std::pair<unsigned, std::vector<const Change*>>> groups(byKinds.begin(), byKinds.end());
    // Small groups first: the one object that was moved tells more than the 5,000 that were hidden.
    std::stable_sort(groups.begin(), groups.end(),
                     [](const auto& a, const auto& b) { return a.second.size() < b.second.size(); });

    out["groups"] = json::array();
    size_t left = limit;
    bool cut = false;
    for (const auto& [kinds, nodes] : groups) {
        const size_t shown = std::min(nodes.size(), std::max<size_t>(left, 1));
        json names = json::array();
        for (size_t i = 0; i < shown; ++i) names.push_back(Called(*nodes[i]));
        out["groups"].push_back({{"what", What(kinds)}, {"count", nodes.size()}, {"names", std::move(names)}});
        left -= std::min(left, shown);
        cut = cut || shown < nodes.size();
    }
    if (cut)
        out["next"] = "Names are cut at " + std::to_string(limit) + ", counts are not. Ask again with a higher limit, "
                      "or take sdk.changes(" + std::to_string(since) + ") in a script for every node.";
    return out;
}

json Nodes(unsigned long long since) {
    const Changes changes = Read(since);
    json out = Begin(changes);
    if (!changes.complete) return out;
    out["nodes"] = json::array();
    for (const Change& change : changes.nodes)
        out["nodes"].push_back({{"handle", change.handle}, {"name", change.name}, {"what", What(change.kinds)}});
    return out;
}

}  // namespace SceneReport
