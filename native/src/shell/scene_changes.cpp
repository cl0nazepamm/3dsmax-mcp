#include "mcp_bridge/scene_changes.h"
#include "mcp_bridge/handler_helpers.h"
#include "mcp_bridge/host_api.h"

#include <ISceneEventManager.h>
#include <notify.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <deque>
#include <stdexcept>
#include <unordered_map>

using json = nlohmann::json;

namespace SceneChanges {
namespace {

using NodeKey = NodeEventNamespace::NodeKey;

// Beyond this many changed nodes (about 20 MB) the rows start over.
constexpr size_t kMostNodes = 250000;
constexpr size_t kMostNotes = 64;

struct Noted {
    unsigned long long at;
    json entry;
};

std::unordered_map<NodeKey, unsigned> g_gathered;                            // handed over, not counted yet
std::unordered_map<NodeKey, std::array<unsigned, kMcpChangeKinds>> g_nodes;  // the count of each kind's last change
std::unordered_map<NodeKey, std::string> g_deletedNames;
std::deque<Noted> g_notes;
unsigned long long g_seq = 1;
unsigned long long g_knownSince = 1;  // the oldest count Since() can answer for
std::atomic<unsigned long long> g_epoch{1};
SceneEventNamespace::CallbackKey g_key = 0;  // 0: not gathering

class NodeEvents final : public INodeEventCallback {
public:
    void Added(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeAdded); }
    void Deleted(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeDeleted); }
    void NameChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeName); }
    void ControllerStructured(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeTransform); }
    void ControllerOtherEvent(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeTransform); }
    void GeometryChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeGeometry); }
    void TopologyChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeGeometry); }
    void MappingChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeGeometry); }
    void ExtentionChannelChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeGeometry); }
    void ModelOtherEvent(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeGeometry); }
    void ModelStructured(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeModifiers); }
    void MaterialStructured(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeMaterial); }
    void MaterialOtherEvent(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeMaterial); }
    void LinkChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeParent); }
    void HierarchyOtherEvent(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeParent); }
    void LayerChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeLayer); }
    void GroupChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeGroup); }
    void HideChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeVisibility); }
    void FreezeChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeFrozen); }
    void WireColorChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeProperties); }
    void RenderPropertiesChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeProperties); }
    void DisplayPropertiesChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeProperties); }
    void UserPropertiesChanged(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeProperties); }
    void PropertiesOtherEvent(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeProperties); }
    void DisplayOtherEvent(NodeKeyTab& nodes) override { Gather(nodes, kMcpChangeProperties); }

private:
    static void Gather(const NodeKeyTab& nodes, unsigned kind) {
        for (int i = 0; i < nodes.Count(); ++i) g_gathered[nodes[i]] |= kind;
    }
};

NodeEvents g_events;

// Forgets the rows: Since() can answer from the current count on.
void Forget() {
    g_nodes.clear();
    g_deletedNames.clear();
    g_notes.clear();
    g_knownSince = g_seq;
}

// Once deleted, only the undo buffer still has the node, if anything does.
void NodeDeleted(void*, NotifyInfo* info) {
#if MAX_SDK_VERSION >= 2027
    INode* node = GetNotifyParam<NOTIFY_SCENE_PRE_DELETED_NODE>(info);
#else
    INode* node = static_cast<INode*>(info->callParam);
#endif
    if (!node) return;
    if (g_deletedNames.size() >= kMostNodes) g_deletedNames.clear();
    g_deletedNames[NodeEventNamespace::GetKeyByNode(node)] = HandlerHelpers::WideToUtf8(node->GetName());
}

void StartGathering() {
    ISceneEventManager* manager = GetISceneEventManager();
    if (manager) g_key = manager->RegisterCallback(&g_events, TRUE /* polling */);
    if (!g_key) throw std::runtime_error("3ds Max does not report scene changes: its scene event manager is missing.");
    RegisterNotification(NodeDeleted, nullptr, NOTIFY_SCENE_PRE_DELETED_NODE);
}

void StopGathering() {
    if (!g_key) return;
    UnRegisterNotification(NodeDeleted, nullptr, NOTIFY_SCENE_PRE_DELETED_NODE);
    if (ISceneEventManager* manager = GetISceneEventManager()) manager->UnRegisterCallback(g_key);
    g_key = 0;
    g_gathered.clear();
}

void SceneReplaced(void*, NotifyInfo*) { Reset(); }
constexpr int kReplacing[] = {NOTIFY_FILE_POST_OPEN, NOTIFY_SYSTEM_POST_RESET, NOTIFY_SYSTEM_POST_NEW};

}  // namespace

void Start() {
    for (const int code : kReplacing) RegisterNotification(SceneReplaced, nullptr, code);
}

void Stop() {
    for (const int code : kReplacing) UnRegisterNotification(SceneReplaced, nullptr, code);
    StopGathering();
}

unsigned long long Seq() {
    if (!g_key) StartGathering();
    GetISceneEventManager()->TriggerMessages(g_key);
    if (g_gathered.empty()) return g_seq;

    ++g_seq;
    if (g_nodes.size() + g_gathered.size() > kMostNodes) {
        Forget();
    } else {
        for (const auto& [key, kinds] : g_gathered) {
            auto& last = g_nodes[key];
            for (int kind = 0; kind < kMcpChangeKinds; ++kind)
                if (kinds & (1u << kind)) last[kind] = static_cast<unsigned>(g_seq);
            // Undoing its creation removes a node without NodeDeleted.
            if (!(kinds & kMcpChangeDeleted) || g_deletedNames.count(key)) continue;
            if (INode* node = NodeEventNamespace::GetNodeByKey(key))
                g_deletedNames[key] = HandlerHelpers::WideToUtf8(node->GetName());
        }
    }
    g_gathered.clear();
    return g_seq;
}

void Note(const std::string& type, const json& details) {
    g_notes.push_back({++g_seq, {{"type", type}, {"details", details}}});
    if (g_notes.size() <= kMostNotes) return;
    g_knownSince = std::max(g_knownSince, g_notes.front().at);
    g_notes.pop_front();
}

json Since(unsigned long long since) {
    json nodes = json::array();
    for (const auto& [key, last] : g_nodes) {
        unsigned kinds = 0;
        for (int kind = 0; kind < kMcpChangeKinds; ++kind)
            if (last[kind] > since) kinds |= 1u << kind;
        if (!kinds) continue;
        json row = json::array({static_cast<unsigned long long>(key), kinds});
        const auto name = g_deletedNames.find(key);
        if (name != g_deletedNames.end()) row.push_back(name->second);
        nodes.push_back(std::move(row));
    }
    json notes = json::array();
    for (const Noted& note : g_notes)
        if (note.at > since) notes.push_back(note.entry);
    return {{"complete", since >= g_knownSince && since <= g_seq}, {"nodes", std::move(nodes)}, {"notes", std::move(notes)}};
}

void Reset() {
    ++g_epoch;
    ++g_seq;
    // The next Seq() starts gathering anew. Kept on (ResetMessages), the manager
    // reports the first edit of each loaded node as the node being added.
    StopGathering();
    Forget();
}

unsigned long long Epoch() { return g_epoch.load(); }

}  // namespace SceneChanges
