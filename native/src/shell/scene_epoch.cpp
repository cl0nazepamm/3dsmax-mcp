#include "mcp_bridge/scene_epoch.h"

#include <max.h>
#include <notify.h>

#include <atomic>

namespace SceneEpoch {
namespace {

std::atomic<unsigned long long> g_epoch{0};

void OnReplaced(void*, NotifyInfo*) { Replaced(); }
constexpr int kReplacing[] = {NOTIFY_FILE_POST_OPEN, NOTIFY_SYSTEM_POST_RESET, NOTIFY_SYSTEM_POST_NEW};

}  // namespace

void Start() {
    for (const int code : kReplacing) RegisterNotification(OnReplaced, nullptr, code);
}

void Stop() {
    for (const int code : kReplacing) UnRegisterNotification(OnReplaced, nullptr, code);
}

unsigned long long Current() { return g_epoch.load(); }

void Replaced() { ++g_epoch; }

}  // namespace SceneEpoch
