#include "mcp_bridge/scene_changes.h"
#include "mcp_bridge/scene_change_log.h"
#include "mcp_bridge/handler_helpers.h"
#include "mcp_bridge/host_api.h"

#include <ISceneEventManager.h>
#include <notify.h>

#include <cstdint>
#include <ctime>
#include <stdexcept>
#include <unordered_map>

using json = nlohmann::json;

namespace SceneChanges {
namespace {

using NodeKey = NodeEventNamespace::NodeKey;

// Counts from the clock in seconds, so that no session repeats the counts of an earlier one.
ChangeLog g_log(static_cast<unsigned long long>(std::time(nullptr)));
std::unordered_map<uint64_t, unsigned> g_gathered;  // delivered by TriggerMessages, not counted yet
SceneEventNamespace::CallbackKey g_key = 0;         // 0: not gathering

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
        for (int i = 0; i < nodes.Count(); ++i) g_gathered[static_cast<uint64_t>(nodes[i])] |= kind;
    }
};

NodeEvents g_events;

// Once deleted, only the undo buffer still has the node, if anything does.
void NodeDeleted(void*, NotifyInfo* info) {
#if MAX_SDK_VERSION >= 2027
    INode* node = GetNotifyParam<NOTIFY_SCENE_PRE_DELETED_NODE>(info);
#else
    INode* node = static_cast<INode*>(info->callParam);
#endif
    if (!node) return;
    g_log.RememberDeletedName(static_cast<uint64_t>(NodeEventNamespace::GetKeyByNode(node)),
                              HandlerHelpers::WideToUtf8(node->GetName()));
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

    if (g_log.RecordBatch(g_gathered)) {
        for (const auto& [key, kinds] : g_gathered) {
            // Undoing its creation removes a node without NodeDeleted.
            if (!(kinds & kMcpChangeDeleted) || g_log.HasDeletedName(key)) continue;
            if (INode* node = NodeEventNamespace::GetNodeByKey(static_cast<NodeKey>(key)))
                g_log.RememberDeletedName(key, HandlerHelpers::WideToUtf8(node->GetName()));
        }
    }
    g_gathered.clear();
    return g_log.Seq();
}

void Note(const std::string& type, const json& details) { g_log.Note(type, details); }

json Since(unsigned long long since) { return g_log.Since(since); }

void Reset() {
    // The next Seq() starts gathering anew. Kept on (ResetMessages), the manager
    // reports the first edit of each loaded node as the node being added.
    StopGathering();
    g_log.Reset();
}

unsigned long long Epoch() { return g_log.Epoch(); }

}  // namespace SceneChanges
