#pragma once
#include "mcp_bridge/host_api.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cstddef>
#include <functional>
#include <iterator>
#include <map>
#include <optional>
#include <string>
#include <utility>
#include <vector>

// What changed in the scene since an edit count, as scene_delta and a refused
// scene_patch tell an agent. Groups() and Nodes() run on Max's main thread;
// FormatGroups() and FormatNodes() are SDK-independent and unit-tested directly.
namespace SceneReport {

// Returns the node's current UTF-8 name when it is in the scene, or nullopt
// when it has been deleted.
using NodeNameLookup = std::function<std::optional<std::string>(unsigned long long)>;

// Every changed node, those with the same changes in one group:
// {"unchanged", "groups": [{"what": ["transform"], "count", "names"}, ...], "other"?}.
// The counts are always whole; `names` caps at `limit` across groups (at least
// one per group), and `next` says how to get the rest. {"incomplete", "next"}
// when `since` cannot be answered.
nlohmann::json Groups(unsigned long long since, size_t limit);

// {"unchanged", "nodes": [{"handle", "name", "what"}, ...], "other"?}, or "incomplete".
nlohmann::json Nodes(unsigned long long since);

namespace Detail {

// In the order of the kMcpChange* bits.
inline constexpr const char* kWhat[] = {"added",  "deleted", "name",  "transform",  "geometry", "modifiers", "material",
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
    nlohmann::json other;       // edits no node reports
};

inline nlohmann::json What(unsigned kinds) {
    nlohmann::json what = nlohmann::json::array();
    for (int kind = 0; kind < kMcpChangeKinds; ++kind)
        if (kinds & (1u << kind)) what.push_back(kWhat[kind]);
    return what;
}

// The net change: a node that came and went is none, a new one is only "added".
inline Changes Read(const nlohmann::json& report, const NodeNameLookup& lookup) {
    Changes changes{report["complete"].get<bool>(), {}, nlohmann::json::array()};
    for (const nlohmann::json& row : report["nodes"]) {
        Change change{row[0].get<unsigned long long>(), row[1].get<unsigned>(), {}};
        const bool isNew = (change.kinds & kMcpChangeAdded) != 0;
        if (const std::optional<std::string> liveName = lookup(change.handle)) {
            change.kinds = isNew ? kMcpChangeAdded : change.kinds & ~kMcpChangeDeleted;
            change.name = *liveName;
        } else {
            if (isNew) continue;
            change.kinds = kMcpChangeDeleted;
            if (row.size() > 2) change.name = row[2].get<std::string>();
        }
        if (change.kinds) changes.nodes.push_back(std::move(change));
    }
    std::sort(changes.nodes.begin(), changes.nodes.end(),
              [](const Change& a, const Change& b) { return a.handle < b.handle; });
    for (const nlohmann::json& note : report["notes"]) {
        nlohmann::json entry = note["details"];
        entry["what"] = note["type"];
        changes.other.push_back(std::move(entry));
    }
    return changes;
}

// What both reports begin with.
inline nlohmann::json Begin(const Changes& changes) {
    if (!changes.complete)
        return {{"unchanged", false},
                {"incomplete", true},
                {"next", "The scene was replaced since then (new, open, reset, fetch), more changed than is kept, or "
                         "the count is from another 3ds Max session. Read again what you need and go on from "
                         "sceneSeq."}};
    nlohmann::json out = {{"unchanged", changes.nodes.empty() && changes.other.empty()}};
    if (!changes.other.empty()) out["other"] = changes.other;
    return out;
}

// A deleted node nobody can name any more goes by its handle.
inline std::string Called(const Change& change) {
    return change.name.empty() ? "#" + std::to_string(change.handle) : change.name;
}

}  // namespace Detail

inline nlohmann::json FormatGroups(const nlohmann::json& raw, unsigned long long since, size_t limit,
                                   const NodeNameLookup& lookup) {
    const Detail::Changes changes = Detail::Read(raw, lookup);
    nlohmann::json out = Detail::Begin(changes);
    if (!changes.complete || changes.nodes.empty()) return out;

    std::map<unsigned, std::vector<const Detail::Change*>> byKinds;
    for (const Detail::Change& change : changes.nodes) byKinds[change.kinds].push_back(&change);
    std::vector<std::pair<unsigned, std::vector<const Detail::Change*>>> groups(byKinds.begin(), byKinds.end());
    // Small groups first: the one object that was moved tells more than the 5,000 that were hidden.
    std::stable_sort(groups.begin(), groups.end(),
                     [](const auto& a, const auto& b) { return a.second.size() < b.second.size(); });

    out["groups"] = nlohmann::json::array();
    size_t left = limit;
    bool cut = false;
    for (const auto& [kinds, nodes] : groups) {
        const size_t shown = std::min(nodes.size(), std::max<size_t>(left, 1));
        nlohmann::json names = nlohmann::json::array();
        for (size_t i = 0; i < shown; ++i) names.push_back(Detail::Called(*nodes[i]));
        out["groups"].push_back({{"what", Detail::What(kinds)}, {"count", nodes.size()}, {"names", std::move(names)}});
        left -= std::min(left, shown);
        cut = cut || shown < nodes.size();
    }
    if (cut)
        out["next"] = "Names are cut at " + std::to_string(limit) + ", counts are not. Ask again with a higher limit, "
                      "or take sdk.changes(" + std::to_string(since) + ") in a script for every node.";
    return out;
}

inline nlohmann::json FormatNodes(const nlohmann::json& raw, const NodeNameLookup& lookup) {
    const Detail::Changes changes = Detail::Read(raw, lookup);
    nlohmann::json out = Detail::Begin(changes);
    if (!changes.complete) return out;
    out["nodes"] = nlohmann::json::array();
    for (const Detail::Change& change : changes.nodes)
        out["nodes"].push_back({{"handle", change.handle}, {"name", change.name}, {"what", Detail::What(change.kinds)}});
    return out;
}

}  // namespace SceneReport
