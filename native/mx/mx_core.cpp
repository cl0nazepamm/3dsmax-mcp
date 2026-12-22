// Names, time, node identity and value conversion shared by every binding.
#include "mx_common.h"
#include "mcp_bridge/param_codec.h"

#include <iInstanceMgr.h>

namespace mx {
inline namespace MX_ABI_TAG {

// ── Names and suggestions ────────────────────────────────────────

std::string Lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return (char)std::tolower(c); });
    return s;
}

std::string Trim(const std::string& s) {
    const char* space = " \t\n\r\f\v";
    const size_t first = s.find_first_not_of(space);
    return first == std::string::npos ? std::string() : s.substr(first, s.find_last_not_of(space) - first + 1);
}

static size_t EditDistance(const std::string& a, const std::string& b) {
    std::vector<size_t> row(b.size() + 1);
    for (size_t j = 0; j <= b.size(); ++j) row[j] = j;
    for (size_t i = 1; i <= a.size(); ++i) {
        size_t diagonal = row[0];
        row[0] = i;
        for (size_t j = 1; j <= b.size(); ++j) {
            const size_t above = row[j];
            row[j] = std::min({row[j] + 1, row[j - 1] + 1, diagonal + (a[i - 1] == b[j - 1] ? 0 : 1)});
            diagonal = above;
        }
    }
    return row[b.size()];
}

std::string Suggest(const std::string& wanted, const std::vector<std::string>& names) {
    const std::string key = Lower(wanted);
    const std::string* best = nullptr;
    size_t bestDistance = std::max<size_t>(2, key.size() / 3) + 1;
    for (const std::string& name : names) {
        const size_t d = EditDistance(key, Lower(name));
        if (d < bestDistance) { bestDistance = d; best = &name; }
    }
    // Else the shortest name that starts with it: "Physical" -> "PhysicalMaterial".
    if (!best && key.size() >= 3) {
        for (const std::string& name : names)
            if (Lower(name).rfind(key, 0) == 0 && (!best || name.size() < best->size())) best = &name;
    }
    // Else the shortest name that contains it: "angle" -> "BendAngle".
    if (!best && key.size() >= 4) {
        for (const std::string& name : names)
            if (Lower(name).find(key) != std::string::npos && (!best || name.size() < best->size())) best = &name;
    }
    return best ? " Did you mean '" + *best + "'?" : std::string();
}

std::string Join(const std::vector<std::string>& names, size_t limit) {
    std::string out;
    for (size_t i = 0; i < names.size() && i < limit; ++i) {
        if (i) out += ", ";
        out += names[i];
    }
    if (names.size() > limit) out += ", ... (" + std::to_string(names.size()) + " in all)";
    return out;
}

std::string WithArticle(const std::string& noun) {
    const bool vowel = !noun.empty() && std::string("aeiou").find(noun[0]) != std::string::npos;
    return (vowel ? "an " : "a ") + noun;
}

std::string TypeNameOf(nb::handle value) { return nb::type_name(value.type()).c_str(); }
std::string ReprOf(nb::handle value) { return nb::repr(value).c_str(); }

// ── Time ─────────────────────────────────────────────────────────

std::vector<TimeValue>& TimeStack() {
    static std::vector<TimeValue> stack;
    return stack;
}

TimeValue Now() {
    const auto& stack = TimeStack();
    return stack.empty() ? GetCOREInterface()->GetTime() : stack.back();
}

// ── Nodes ────────────────────────────────────────────────────────

// A deleted node can outlive its deletion in the undo buffer; it has no parent.
bool InScene(INode* node) { return node && node->GetParentNode(); }

INode* Resolve(const Node& n) {
    RequireMain();
    INode* node = HandlerHelpers::FindNodeByHandle(n.handle);
    if (!InScene(node)) throw NotFound("node #" + std::to_string(n.handle) + " is no longer in the scene");
    return node;
}

std::vector<INode*> AllNodes() {
    std::vector<INode*> all;
    HandlerHelpers::CollectNodes(GetCOREInterface()->GetRootNode(), all);
    return all;
}

Object* BaseObject(INode* node) {
    Object* object = node->GetObjectRef();
    return object ? object->FindBaseObject() : nullptr;
}

std::string ClassOf(INode* node) {
    Object* base = BaseObject(node);
    return base ? HandlerHelpers::MaxScriptVisibleClassName(base) : std::string("Unknown");
}

// What a pymxs value (rt.getNodeByName("Box001"), rt.PhysicalMaterial()) stands for in the scene, or null. Its own
// .handle is the node's number in the scene file, not the handle used here.
static bool IsPymxs(nb::handle value) {
    return !std::strcmp(Py_TYPE(value.ptr())->tp_name, "pymxs.MXSWrapperBase") || TypeNameOf(value) == "MXSWrapperBase";
}

bool IsPymxsColor(nb::handle value) {
    return IsPymxs(value) && !FromPymxs(value) && nb::hasattr(value, "r") && nb::hasattr(value, "g") && nb::hasattr(value, "b");
}

Animatable* FromPymxs(nb::handle value) {
    if (!IsPymxs(value)) return nullptr;
    try {
        const nb::object handle = nb::module_::import_("pymxs").attr("runtime").attr("getHandleByAnim")(value);
        return IsInteger(handle) ? Animatable::GetAnimByHandle((AnimHandle)nb::cast<unsigned long long>(handle)) : nullptr;
    } catch (nb::python_error&) {
        return nullptr;  // a number, a point, a class: nothing in the scene
    }
}

Node FindNode(nb::handle key) {
    RequireMain();
    if (Animatable* anim = FromPymxs(key)) {
        if (anim->SuperClassID() == BASENODE_CLASS_ID && InScene(static_cast<INode*>(anim))) return Wrap(static_cast<INode*>(anim));
        throw BadParam("the pymxs value given is no node of the scene");
    }
    if (nb::isinstance<Node>(key)) {
        Node n = nb::cast<Node>(key);
        Resolve(n);
        return n;
    }
    if (IsInteger(key)) {
        Node n{(AnimHandle)nb::cast<unsigned long long>(key)};
        Resolve(n);
        return n;
    }
    // An mx.Node from the tool layer (or anything with handle and name):
    // its handle when it has one, else its name.
    if (!nb::isinstance<nb::str>(key) && nb::hasattr(key, "handle") && nb::hasattr(key, "name")) {
        nb::object handle = key.attr("handle");
        return FindNode(IsInteger(handle) ? handle : key.attr("name"));
    }
    if (!nb::isinstance<nb::str>(key))
        throw BadParam("a node is given by name, by handle or as a Node, not as " + TypeNameOf(key));
    const std::string name = nb::cast<std::string>(key);
    const std::vector<INode*> matches = HandlerHelpers::CollectNodesByName(name);
    if (matches.empty()) {
        std::vector<std::string> names;
        for (INode* node : AllNodes()) names.push_back(NodeName(node));
        throw NotFound("no node named '" + name + "'." + Suggest(name, names));
    }
    if (matches.size() > 1) {
        std::vector<std::string> handles;
        for (INode* node : matches) handles.push_back("#" + std::to_string(Animatable::GetHandleByAnim(node)));
        throw Ambiguous(std::to_string(matches.size()) + " nodes are named '" + name + "' (" + Join(handles) +
                        "); pass the handle instead");
    }
    return Wrap(matches.front());
}

// A Node, a name, a handle, or a list of them.
int InstanceCount(INode* node) {
    INodeTab nodes;
    return int(IInstanceMgr::GetInstanceMgr()->GetInstances(*node, nodes));
}

std::vector<INode*> NodeList(nb::handle nodes, const char* what, bool allow_empty) {
    std::vector<INode*> out;
    if (IsSequence(nodes)) {
        for (nb::handle item : nodes) out.push_back(Resolve(FindNode(item)));
    } else {
        out.push_back(Resolve(FindNode(nodes)));
    }
    if (out.empty() && !allow_empty) throw BadParam(std::string(what) + " needs at least one node");
    return out;
}

// ── Classes ──────────────────────────────────────────────────────

// The registry of every class by superclass; the plugin DLL list can omit
// classes that load later (the Point helper, for one). MAXScript names win
// over UI and internal names. Only the matched plugin is loaded.
ClassDesc* FindClass(const std::string& name, std::initializer_list<SClass_ID> supers) {
    RequireMain();
    const std::vector<SClass_ID> kinds(supers);
    if (ClassDesc* cd = HandlerHelpers::ScriptClassDesc(name, kinds)) return cd;
    const std::wstring wanted = Utf8ToWide(name);
    ScopedMaxScriptEvaluationContext context;
    auto& directory = ClassDirectory::GetInstance();
    // Last, the name with its spaces and underscores left out or put in: EditPoly, Torus_knot.
    enum Pass { ScriptNames, UiNames, Loose };
    for (Pass pass : {ScriptNames, UiNames, Loose}) {
        for (SClass_ID super : supers) {
            SubClassList* list = directory.GetClassList(super);
            if (!list) continue;
            for (int i = list->GetFirst(ACC_PUBLIC); i >= 0; i = list->GetNext(ACC_PUBLIC)) {
                ClassEntry& entry = (*list)[i];
                const Class_ID id = entry.ClassID();
                bool matches = false;
                if (pass == Loose) {
                    const std::string folded = ParamCodec::Folded(name);
                    matches = !folded.empty() && (ParamCodec::Folded(WideToUtf8(entry.ClassName().data())) == folded ||
                                                  ParamCodec::Folded(WideToUtf8(entry.NonLocalizedClassName().data())) == folded);
                } else if (pass == ScriptNames) {
                    Class_ID lookup = id;
                    MAXClass* cls = MAXClass::lookup_class(&lookup, super, false);
                    matches = cls && cls->name && _wcsicmp(cls->name->to_string(), wanted.c_str()) == 0;
                } else {
                    matches = _wcsicmp(entry.ClassName().data(), wanted.c_str()) == 0 ||
                              _wcsicmp(entry.NonLocalizedClassName().data(), wanted.c_str()) == 0;
                }
                if (!matches) continue;
                ClassDesc* cd = entry.FullCD();
                if (!cd || cd->SuperClassID() != super || cd->ClassID() != id)
                    throw MaxError("3ds Max returned a different class for '" + name + "'");
                return cd;
            }
        }
    }
    return HandlerHelpers::ScriptClassDesc(name, kinds, true);
}

std::vector<std::string> ClassNames(std::initializer_list<SClass_ID> supers) {
    std::vector<std::string> names;
    auto& directory = ClassDirectory::GetInstance();
    for (SClass_ID super : supers) {
        SubClassList* list = directory.GetClassList(super);
        if (!list) continue;
        for (int i = list->GetFirst(ACC_PUBLIC); i >= 0; i = list->GetNext(ACC_PUBLIC))
            names.push_back(WideToUtf8((*list)[i].NonLocalizedClassName().data()));
    }
    return names;
}

// ── Values ───────────────────────────────────────────────────────

std::vector<float> Floats(nb::handle value, size_t lo, size_t hi, const std::string& what) {
    std::vector<float> xs;
    const std::string count = lo == hi ? std::to_string(lo) : std::to_string(lo) + "-" + std::to_string(hi);
    const bool pymxs = IsPymxs(value);
    try {
        if (pymxs && !FromPymxs(value) && nb::hasattr(value, "x") && nb::hasattr(value, "y") && nb::hasattr(value, "z")) {
            for (const char* part : {"x", "y", "z", "w"})  // rt.eulerAngles and rt.quat have no items
                if (nb::hasattr(value, part)) xs.push_back(nb::cast<float>(value.attr(part)));
        } else if (pymxs && nb::len(value) == 0) {
            // A node, a material, a modifier: walking over one never ends.
            throw BadParam(what + " expects " + count + " numbers, got " + ReprOf(value));
        } else {
            xs = nb::cast<std::vector<float>>(value);
        }
    } catch (const nb::cast_error&) {
        throw BadParam(what + " expects " + count + " numbers, got " + TypeNameOf(value));
    }
    if (xs.size() < lo || xs.size() > hi)
        throw BadParam(what + " expects " + count + " numbers, got " + std::to_string(xs.size()));
    return xs;
}

// (r, g, b[, a]) as 0-1 floats, or "#rrggbb".
std::vector<float> ColorFloats(nb::handle value, const std::string& what) {
    if (nb::isinstance<nb::str>(value)) {
        const std::string text = nb::cast<std::string>(value);
        unsigned r = 0, g = 0, b = 0;
        const bool digits = text.size() == 7 && text[0] == '#' && text.find_first_not_of("0123456789abcdefABCDEF", 1) == std::string::npos;
        if (!digits || std::sscanf(text.c_str() + 1, "%02x%02x%02x", &r, &g, &b) != 3)
            throw BadParam(what + " takes a color as (r, g, b), each 0-1, or '#rrggbb', not '" + text + "'");
        return {r / 255.0f, g / 255.0f, b / 255.0f};
    }
    // rt.color(255, 0, 0) counts to 255.
    if (IsPymxsColor(value))
        return {nb::cast<float>(value.attr("r")) / 255.0f, nb::cast<float>(value.attr("g")) / 255.0f,
                nb::cast<float>(value.attr("b")) / 255.0f};
    return Floats(value, 3, 4, what);
}

std::vector<float> SceneColorFloats(nb::handle value, const std::string& what) {
    std::vector<float> rgb = ColorFloats(value, what);
    if (nb::isinstance<nb::str>(value)) {
        const auto scene = SceneColor::FromScreen(rgb[0], rgb[1], rgb[2]);
        std::copy(scene.begin(), scene.end(), rgb.begin());
    }
    return rgb;
}

// ── Undo records ─────────────────────────────────────────────────
// 3ds Max records neither a node's hidden flag nor a material's name. The
// records live in this module, which Python never unloads.

class HiddenRestore final : public RestoreObj {
public:
    HiddenRestore(INode* node, bool before, bool after)
        : node_(Animatable::GetHandleByAnim(node)), before_(before), after_(after) {}
    void Restore(int) override { Apply(before_); }
    void Redo() override { Apply(after_); }
    int Size() override { return int(sizeof(*this)); }
    MSTR Description() override { return MSTR(_M("Hide")); }

private:
    void Apply(bool hidden) {
        if (INode* node = HandlerHelpers::FindNodeByHandle(node_)) node->Hide(hidden ? TRUE : FALSE);
    }
    AnimHandle node_;
    bool before_, after_;
};

class NameRestore final : public RestoreObj {
public:
    NameRestore(MtlBase* base, const MSTR& after)
        : base_(Animatable::GetHandleByAnim(base)), before_(base->GetName()), after_(after) {}
    void Restore(int) override { Apply(before_); }
    void Redo() override { Apply(after_); }
    int Size() override { return int(sizeof(*this)); }
    MSTR Description() override { return MSTR(_M("Rename")); }

private:
    void Apply(const MSTR& name) {
        Animatable* anim = Animatable::GetAnimByHandle(base_);
        if (anim && !anim->TestAFlag(A_IS_DELETED)) static_cast<MtlBase*>(anim)->SetName(name);
    }
    AnimHandle base_;
    MSTR before_, after_;
};

void SetHidden(INode* node, bool hidden) {
    const bool before = node->IsHidden() != 0;
    if (theHold.Holding()) theHold.Put(new HiddenRestore(node, before, hidden));
    node->Hide(hidden ? TRUE : FALSE);
}

void SetMtlName(MtlBase* base, const std::string& name) {
    const MSTR to(Utf8ToWide(name).c_str());
    if (theHold.Holding()) theHold.Put(new NameRestore(base, to));
    base->SetName(to);
}

DWORD ToWireColor(nb::handle value, const std::string& what) {
    const std::vector<float> rgb = ColorFloats(value, what);
    if (std::any_of(rgb.begin(), rgb.end(), [](float x) { return x < 0.0f || x > 1.0f; }))
        throw BadParam(what + " takes 0-1 floats (divide 0-255 values by 255) or '#rrggbb', got " + ReprOf(value));
    auto byte = [](float x) { return (BYTE)std::lround(x * 255.0f); };
    return RGB(byte(rgb[0]), byte(rgb[1]), byte(rgb[2]));
}

Point3 ToPoint3(nb::handle value, const std::string& what) {
    const auto xs = Floats(value, 3, 3, what);
    return Point3(xs[0], xs[1], xs[2]);
}

} // namespace MX_ABI_TAG
} // namespace mx
