#include "mcp_bridge/native_handlers.h"
#include "mcp_bridge/script_hold.h"
#include "mcp_bridge/param_codec.h"
#include "mcp_bridge/handler_helpers.h"
#include "mcp_bridge/spatial_snapshot.h"
#include "mcp_bridge/core_bridge.h"

#include <iparamb2.h>
#include <istdplug.h>
#include <decomp.h>
#include <set>
#include <cmath>
#include <unordered_map>

using json = nlohmann::json;
using namespace HandlerHelpers;

// ── native:get_object_properties ────────────────────────────────
std::string NativeHandlers::GetObjectProperties(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);
        INode* node = ResolveNodeFromPayload(p);

        Interface* ip = GetCOREInterface();
        TimeValue t = ip->GetTime();

        json result;
        result["name"] = WideToUtf8(node->GetName());
        result["handle"] = NodeHandle(node);

        // Class info
        ObjectState os = node->EvalWorldState(t);
        result["class"] = ObjectClassName(os.obj);
        // Get superclass name via MAXScript — no direct SDK method
        if (os.obj) {
            SClass_ID scid = os.obj->SuperClassID();
            if (scid == GEOMOBJECT_CLASS_ID) result["superclass"] = "GeometryClass";
            else if (scid == CAMERA_CLASS_ID) result["superclass"] = "camera";
            else if (scid == LIGHT_CLASS_ID) result["superclass"] = "light";
            else if (scid == SHAPE_CLASS_ID) result["superclass"] = "shape";
            else if (scid == HELPER_CLASS_ID) result["superclass"] = "helper";
            else if (scid == SYSTEM_CLASS_ID) result["superclass"] = "system";
            else result["superclass"] = "Unknown";
        } else {
            result["superclass"] = "Unknown";
        }

        // Transform
        Matrix3 tm = node->GetNodeTM(t);
        Point3 pos = tm.GetTrans();
        result["position"] = json::array({pos.x, pos.y, pos.z});

        // Rotation (as Euler angles)
        AffineParts ap;
        decomp_affine(tm, &ap);
        float euler[3];
        QuatToEuler(ap.q, euler, EULERTYPE_XYZ);
        result["rotation"] = json::array({RadToDeg(euler[0]), RadToDeg(euler[1]), RadToDeg(euler[2])});

        // Scale
        result["scale"] = json::array({ap.k.x, ap.k.y, ap.k.z});

        // Hierarchy
        INode* parent = node->GetParentNode();
        result["parent"] = (parent && !parent->IsRootNode()) ?
            json(WideToUtf8(parent->GetName())) : json(nullptr);

        json children = json::array();
        for (int i = 0; i < node->NumberOfChildren(); i++) {
            children.push_back(WideToUtf8(node->GetChildNode(i)->GetName()));
        }
        result["children"] = children;

        // Layer
        result["layer"] = NodeLayerName(node);

        // Wire color
        result["wirecolor"] = NodeWireColor(node);

        // Material
        Mtl* mtl = node->GetMtl();
        result["material"] = mtl ? WideToUtf8(mtl->GetName().data()) : "none";

        // Modifiers
        json mods = json::array();
        Object* objRef = node->GetObjectRef();
        if (objRef && objRef->SuperClassID() == GEN_DERIVOB_CLASS_ID) {
            IDerivedObject* dobj = (IDerivedObject*)objRef;
            for (int m = 0; m < dobj->NumModifiers(); m++) {
                Modifier* mod = dobj->GetModifier(m);
                if (mod) mods.push_back(WideToUtf8(mod->ClassName().data()));
            }
        }
        result["modifiers"] = mods;

        // Mesh stats via snapshot
        result["numVerts"] = nullptr;
        result["numFaces"] = nullptr;
        if (os.obj && os.obj->CanConvertToType(triObjectClassID)) {
            BOOL needDel = FALSE;
            TriObject* tri = (TriObject*)os.obj->ConvertToType(t, triObjectClassID);
            if (tri) {
                Mesh& mesh = tri->GetMesh();
                result["numVerts"] = mesh.getNumVerts();
                result["numFaces"] = mesh.getNumFaces();
                if (tri != os.obj) tri->MaybeAutoDelete();
            }
        }

        // Bounding box dimensions
        if (os.obj) {
            Box3 bbox;
            os.obj->GetDeformBBox(t, bbox);
            Matrix3 nodeTM = node->GetNodeTM(t);
            Point3 corners[8];
            corners[0] = Point3(bbox.Min().x, bbox.Min().y, bbox.Min().z) * nodeTM;
            corners[1] = Point3(bbox.Max().x, bbox.Min().y, bbox.Min().z) * nodeTM;
            corners[2] = Point3(bbox.Min().x, bbox.Max().y, bbox.Min().z) * nodeTM;
            corners[3] = Point3(bbox.Max().x, bbox.Max().y, bbox.Min().z) * nodeTM;
            corners[4] = Point3(bbox.Min().x, bbox.Min().y, bbox.Max().z) * nodeTM;
            corners[5] = Point3(bbox.Max().x, bbox.Min().y, bbox.Max().z) * nodeTM;
            corners[6] = Point3(bbox.Min().x, bbox.Max().y, bbox.Max().z) * nodeTM;
            corners[7] = Point3(bbox.Max().x, bbox.Max().y, bbox.Max().z) * nodeTM;
            Point3 wMin = corners[0], wMax = corners[0];
            for (int c = 1; c < 8; c++) {
                if (corners[c].x < wMin.x) wMin.x = corners[c].x;
                if (corners[c].y < wMin.y) wMin.y = corners[c].y;
                if (corners[c].z < wMin.z) wMin.z = corners[c].z;
                if (corners[c].x > wMax.x) wMax.x = corners[c].x;
                if (corners[c].y > wMax.y) wMax.y = corners[c].y;
                if (corners[c].z > wMax.z) wMax.z = corners[c].z;
            }
            Point3 dims = wMax - wMin;
            result["dimensions"] = json::array({dims.x, dims.y, dims.z});
        }

        return result.dump();
    });
}

// ── Parse a Point3 from string "[x,y,z]" or "x,y,z" ────────────
static bool ParsePoint3(const std::string& s, Point3& out) {
    std::string clean = s;
    clean.erase(std::remove(clean.begin(), clean.end(), '['), clean.end());
    clean.erase(std::remove(clean.begin(), clean.end(), ']'), clean.end());
    clean.erase(std::remove(clean.begin(), clean.end(), ' '), clean.end());
    return sscanf(clean.c_str(), "%f,%f,%f", &out.x, &out.y, &out.z) == 3;
}

// ── Parse a Color from string "(color r g b)" or "r,g,b" or named ──
static bool ParseColor(const std::string& s, DWORD& out) {
    // Named colors
    std::string lower = s;
    std::transform(lower.begin(), lower.end(), lower.begin(), ::tolower);
    if (lower == "red")     { out = RGB(255,0,0); return true; }
    if (lower == "green")   { out = RGB(0,255,0); return true; }
    if (lower == "blue")    { out = RGB(0,0,255); return true; }
    if (lower == "white")   { out = RGB(255,255,255); return true; }
    if (lower == "black")   { out = RGB(0,0,0); return true; }
    if (lower == "yellow")  { out = RGB(255,255,0); return true; }
    if (lower == "orange")  { out = RGB(255,165,0); return true; }
    if (lower == "gray" || lower == "grey") { out = RGB(128,128,128); return true; }

    // Parse "(color r g b)" format
    int r, g, b;
    if (sscanf(s.c_str(), "(color %d %d %d)", &r, &g, &b) == 3 ||
        sscanf(s.c_str(), "color %d %d %d", &r, &g, &b) == 3) {
        out = RGB(r, g, b);
        return true;
    }
    // Parse "[r,g,b]" or "r,g,b"
    std::string clean = s;
    clean.erase(std::remove(clean.begin(), clean.end(), '['), clean.end());
    clean.erase(std::remove(clean.begin(), clean.end(), ']'), clean.end());
    if (sscanf(clean.c_str(), "%d,%d,%d", &r, &g, &b) == 3) {
        out = RGB(r, g, b);
        return true;
    }
    return false;
}

// ── native:set_object_property (Pure SDK) ───────────────────────
std::string NativeHandlers::SetObjectProperty(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);
        std::string prop = p.value("property", "");
        std::string value = p.value("value", "");

        if (prop.empty()) throw std::runtime_error("property is required");

        INode* node = ResolveNodeFromPayload(p);

        Interface* ip = GetCOREInterface();
        TimeValue t = ip->GetTime();

        // Convert prop to lowercase for comparison
        std::string lprop = prop;
        std::transform(lprop.begin(), lprop.end(), lprop.begin(), ::tolower);

        auto propertyResult = [&](const std::string& message) -> std::string {
            json result = NodeIdentityJson(node);
            result["message"] = message;
            result["property"] = prop;
            result["value"] = value;
            if (lprop == "pos" || lprop == "position") {
                result["spatial"] = SpatialSnapshot::BuildSpatialSnapshot(node, t);
            }
            return result.dump();
        };

        // ── Node-level properties (direct SDK) ──────────────────
        if (lprop == "pos" || lprop == "position") {
            Point3 pt;
            if (ParsePoint3(value, pt)) {
                Matrix3 tm = node->GetNodeTM(t);
                const Matrix3 before = tm;
                tm.SetTrans(pt);
                node->SetNodeTM(t, tm);
                if (!SameTransform(before, tm) && SameTransform(before, node->GetNodeTM(t))) {
                    throw std::runtime_error(StructuredErrorPayload(
                        "TRANSFORM_IGNORED",
                        WideToUtf8(node->GetName()) + " did not move: its position controller ignored the edit "
                        "(constraint, script or expression).",
                        {{"ignored", json::array({IgnoredTransformPart(node, "move")})},
                         {"message", kTransformIgnoredAdvice}}));
                }
                ScriptHold::Redraw(t);
                return propertyResult("Set pos on " + WideToUtf8(node->GetName()));
            }
            throw std::runtime_error("Cannot parse Point3 from: " + value);
        }

        if (lprop == "wirecolor") {
            DWORD col;
            if (ParseColor(value, col)) {
                node->SetWireColor(col);
                ScriptHold::Redraw(t);
                return propertyResult("Set wirecolor on " + WideToUtf8(node->GetName()));
            }
            throw std::runtime_error("Cannot parse color from: " + value);
        }

        if (lprop == "name") {
            std::wstring wval = Utf8ToWide(value);
            // Strip quotes
            if (wval.size() >= 2 && wval.front() == L'"' && wval.back() == L'"')
                wval = wval.substr(1, wval.size() - 2);
            node->SetName(wval.c_str());
            return propertyResult("Set name on " + WideToUtf8(node->GetName()));
        }

        const bool flagProperty = lprop == "ishidden" || lprop == "hidden" ||
            lprop == "isfrozen" || lprop == "frozen" || lprop == "renderable";
        bool flag = false;
        if (flagProperty && !ParseBoolLiteral(value, flag))
            throw std::runtime_error("Cannot parse boolean from: " + value + " (use true or false)");

        if (lprop == "ishidden" || lprop == "hidden") {
            node->Hide(flag ? TRUE : FALSE);
            ScriptHold::Redraw(t);
            return propertyResult("Set isHidden on " + WideToUtf8(node->GetName()));
        }

        if (lprop == "isfrozen" || lprop == "frozen") {
            node->Freeze(flag ? TRUE : FALSE);
            ScriptHold::Redraw(t);
            return propertyResult("Set isFrozen on " + WideToUtf8(node->GetName()));
        }

        if (lprop == "renderable") {
            node->SetRenderable(flag ? TRUE : FALSE);
            return propertyResult("Set renderable on " + WideToUtf8(node->GetName()));
        }

        if (lprop == "rotation" || lprop == "scale" || lprop == "transform") {
            throw std::runtime_error(StructuredErrorPayload(
                "BAD_PARAM",
                "set_object_property sets the position but not " + prop +
                    ". Use transform_object(rotate=[x,y,z] degrees, scale=[x,y,z]) or scene_patch transform; "
                    "both apply relative to the current transform."));
        }

        // ── Base object IParamBlock2 properties ─────────────────
        ObjectState os = node->EvalWorldState(t);
        Object* baseObj = node->GetObjectRef();
        // Walk past derived objects to get the base
        while (baseObj && baseObj->SuperClassID() == GEN_DERIVOB_CLASS_ID) {
            baseObj = ((IDerivedObject*)baseObj)->GetObjRef();
        }

        if (baseObj && SetParamByName(baseObj, prop, value, t)) {
            baseObj->NotifyDependents(FOREVER, PART_ALL, REFMSG_CHANGE);
            ScriptHold::Redraw(t);
            return propertyResult("Set " + prop + " on " + WideToUtf8(node->GetName()));
        }

        throw std::runtime_error("Property not found or cannot set: " + prop);
    });
}

// ── Parse MAXScript-style "key:value" param pairs ──────────────
// Input: "radius:25 pos:[0,0,50] name:\"Foo\""
// Returns vector of {key, value} pairs
static std::vector<std::pair<std::string, std::string>> ParseParamString(const std::string& s) {
    std::vector<std::pair<std::string, std::string>> result;
    size_t i = 0;
    while (i < s.size()) {
        // Skip whitespace
        while (i < s.size() && s[i] == ' ') i++;
        if (i >= s.size()) break;

        // Find key (up to ':')
        size_t keyStart = i;
        while (i < s.size() && s[i] != ':') i++;
        if (i >= s.size()) break;
        std::string key = s.substr(keyStart, i - keyStart);
        i++; // skip ':'

        // Parse value — handle brackets and quotes
        size_t valStart = i;
        if (i < s.size() && s[i] == '[') {
            // Scan to matching ']'
            int depth = 1;
            i++;
            while (i < s.size() && depth > 0) {
                if (s[i] == '[') depth++;
                else if (s[i] == ']') depth--;
                i++;
            }
        } else if (i < s.size() && s[i] == '"') {
            // Scan to matching '"'
            i++;
            while (i < s.size() && s[i] != '"') {
                if (s[i] == '\\') i++; // skip escaped char
                i++;
            }
            if (i < s.size()) i++; // skip closing quote
        } else {
            // Scan to next space
            while (i < s.size() && s[i] != ' ') i++;
        }
        std::string val = s.substr(valStart, i - valStart);
        result.push_back({key, val});
    }
    return result;
}

static std::string ToLowerCopy(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), ::tolower);
    return s;
}

static bool HasParam(const std::vector<std::pair<std::string, std::string>>& params,
                     const std::string& key) {
    std::string lkey = ToLowerCopy(key);
    for (const auto& [paramKey, _] : params) {
        if (ToLowerCopy(paramKey) == lkey) {
            return true;
        }
    }
    return false;
}

static void UpsertParam(std::vector<std::pair<std::string, std::string>>& params,
                        const std::string& key,
                        const std::string& value) {
    std::string lkey = ToLowerCopy(key);
    for (auto& [paramKey, paramValue] : params) {
        if (ToLowerCopy(paramKey) == lkey) {
            paramValue = value;
            return;
        }
    }
    params.push_back({key, value});
}

static std::string DefaultCreateObjectParams(const std::string& type) {
    static const std::unordered_map<std::string, std::string> kDefaults = {
        {"box", "length:25 width:25 height:25"},
        {"sphere", "radius:25"},
        {"cylinder", "radius:10 height:25"},
        {"cone", "radius1:15 radius2:0 height:25"},
        {"torus", "radius1:20 radius2:5"},
        {"plane", "length:50 width:50"},
        {"teapot", "radius:15"},
        {"tube", "radius1:15 radius2:10 height:25"},
        {"pyramid", "width:25 depth:25 height:25"},
        {"geosphere", "radius:25"},
        {"hedra", "radius:15"},
        {"torusknot", "radius:20 radius2:4"},
        {"chamferbox", "length:25 width:25 height:25 fillet:2"},
        {"chamfercyl", "radius:10 height:25 fillet:2"},
        {"oiltank", "radius:15 height:25 capheight:5"},
        {"spindle", "radius:15 height:25 capheight:5"},
        {"capsule", "radius:10 height:25"},
    };
    // Torus_Knot, "Torus Knot" and TorusKnot are one class.
    auto it = kDefaults.find(ParamCodec::Folded(type));
    return it != kDefaults.end() ? it->second : "";
}

static std::string JsonValueToParamString(const json& value, bool rawString = false) {
    switch (value.type()) {
    case json::value_t::null:
    case json::value_t::discarded:
        return {};
    case json::value_t::string:
        return rawString ? value.get<std::string>() : value.dump();
    case json::value_t::object:
        return {};
    default:
        return value.dump();
    }
}

static void MergeJsonParams(const json& source,
                            std::vector<std::pair<std::string, std::string>>& out) {
    if (source.type() != json::value_t::object) {
        return;
    }

    for (auto it = source.begin(); it != source.end(); ++it) {
        std::string key = it.key();
        std::string lkey = ToLowerCopy(key);
        if (lkey == "position") {
            key = "pos";
            lkey = "pos";
        }
        std::string value = JsonValueToParamString(it.value(), lkey == "pos");
        if (value.empty()) {
            continue;
        }
        UpsertParam(out, key, value);
    }
}

static std::vector<std::pair<std::string, std::string>> BuildCreateObjectParams(
    const json& payload,
    const std::string& type) {

    std::vector<std::pair<std::string, std::string>> kvPairs;

    auto paramsIt = payload.find("params");
    if (paramsIt != payload.end()) {
        if (paramsIt->type() == json::value_t::string) {
            kvPairs = ParseParamString(paramsIt->get<std::string>());
        } else if (paramsIt->type() == json::value_t::object) {
            MergeJsonParams(*paramsIt, kvPairs);
        }
    }

    if (payload.type() == json::value_t::object) {
        for (auto it = payload.begin(); it != payload.end(); ++it) {
            std::string lkey = ToLowerCopy(it.key());
            if (lkey == "type" || lkey == "name" || lkey == "params" || lkey == "pos_mode") {
                continue;
            }
            json wrapper = json::object();
            wrapper[it.key()] = it.value();
            MergeJsonParams(wrapper, kvPairs);
        }
    }

    for (const auto& [key, value] : ParseParamString(DefaultCreateObjectParams(type))) {
        if (!HasParam(kvPairs, key)) {
            kvPairs.push_back({key, value});
        }
    }

    return kvPairs;
}

// ── native:create_object (Pure SDK) ─────────────────────────────
std::string NativeHandlers::CreateObject(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);
        std::string type = p.value("type", "");
        std::string name = p.value("name", "");
        const SpatialSnapshot::PosMode posMode = SpatialSnapshot::ParsePosMode(p.value("pos_mode", "ground"));

        if (type.empty()) throw std::runtime_error("type is required");

        Interface* ip = GetCOREInterface();
        TimeValue t = ip->GetTime();

        // The class MAXScript calls that (Physical is the camera, although a light's
        // label says Physical too), else by label: geometry first, then the rest.
        ClassDesc* cd = ScriptClassDesc(type, {GEOMOBJECT_CLASS_ID, SHAPE_CLASS_ID, LIGHT_CLASS_ID, CAMERA_CLASS_ID,
                                               HELPER_CLASS_ID, SYSTEM_CLASS_ID});
        if (!cd) cd = FindClassDescByName(type, GEOMOBJECT_CLASS_ID);
        if (!cd) cd = FindClassDescByName(type, SHAPE_CLASS_ID);
        if (!cd) cd = FindClassDescByName(type, LIGHT_CLASS_ID);
        if (!cd) cd = FindClassDescByName(type, CAMERA_CLASS_ID);
        if (!cd) cd = FindClassDescByName(type, HELPER_CLASS_ID);
        if (!cd) cd = FindClassDescByName(type, SYSTEM_CLASS_ID);
        if (!cd) throw std::runtime_error("Unknown object class: " + type);

        // Create the object instance
        Object* obj = (Object*)ip->CreateInstance(cd->SuperClassID(), cd->ClassID());
        if (!obj) throw std::runtime_error("Failed to create instance of: " + type);

        // Create node in scene
        INode* node = ip->CreateObjectNode(obj);
        if (!node) throw std::runtime_error("Failed to create node for: " + type);

        // Set name
        if (!name.empty()) {
            std::wstring wname = Utf8ToWide(name);
            node->SetName(wname.c_str());
        }

        // Parse and apply params via IParamBlock2
        Point3 posOverride(0, 0, 0);
        bool hasPos = false;
        bool anyParamFailed = false;
        json readback, warnings = json::array();
        const bool typedParams = p.contains("params") && p["params"].is_object();
        auto kvPairs = typedParams ? std::vector<std::pair<std::string, std::string>>{} : BuildCreateObjectParams(p, type);

        if (typedParams) {
            // {name: value} through the shared parameter codec. Keys the payload
            // carries beside params and the primitive's defaults fill what it lacks.
            json values = p["params"];
            auto hasKey = [&](const std::string& key) {
                for (auto it = values.begin(); it != values.end(); ++it)
                    if (ToLowerCopy(it.key()) == ToLowerCopy(key)) return true;
                return false;
            };
            for (auto it = p.begin(); it != p.end(); ++it) {
                const std::string lkey = ToLowerCopy(it.key());
                if (lkey == "type" || lkey == "name" || lkey == "params" || lkey == "pos_mode" || lkey == "handle") continue;
                if (!hasKey(it.key())) values[it.key()] = it.value();
            }
            for (const auto& [key, val] : ParseParamString(DefaultCreateObjectParams(type))) {
                const json parsed = json::parse(val, nullptr, false);
                if (!hasKey(key) && ParamCodec::IsNumber(parsed)) values[key] = parsed;
            }
            for (const char* key : {"pos", "position"}) {
                for (auto it = values.begin(); it != values.end(); ++it) {
                    if (ToLowerCopy(it.key()) != key) continue;
                    posOverride = ParamCodec::PointOf(it.value(), key);
                    hasPos = true;
                    values.erase(it);
                    break;
                }
            }
            SuspendAnimate();
            try {
                ParamCodec::Apply(obj, values, t, &readback, &warnings);
                ResumeAnimate();
            } catch (...) {
                ResumeAnimate();
                ip->DeleteNode(node);   // a rejected parameter leaves no half-built object
                throw;
            }
        }

        if (!kvPairs.empty()) {
            for (auto& [key, val] : kvPairs) {
                std::string lkey = key;
                std::transform(lkey.begin(), lkey.end(), lkey.begin(), ::tolower);

                // Handle pos specially — it's a node-level property
                if (lkey == "pos") {
                    if (ParsePoint3(val, posOverride)) {
                        hasPos = true;
                    } else throw std::runtime_error("Invalid position parameter.");
                    continue;
                }

                // Try setting on base object's PB2
                if (!SetParamByName(obj, key, val, t)) {
                    anyParamFailed = true;
                }
            }

            // If any PB2 param failed (e.g. PB1/legacy objects like Capsule, Hedra),
            // fall back to MAXScript to apply all params at once
            if (anyParamFailed) {
                std::string ms = "(local createdNode = getAnimByHandle " + std::to_string(NodeHandle(node)) + "; ";
                for (auto& [key, val] : kvPairs) {
                    std::string lkey = key;
                    std::transform(lkey.begin(), lkey.end(), lkey.begin(), ::tolower);
                    if (lkey == "pos") continue; // handled separately
                    ms += "createdNode." + key + " = " + val + "; ";
                }
                ms += "\"OK\")";
                RunMAXScriptChecked(ms); // A rejected parameter must cancel the dispatcher-owned hold.
            }
        }

        // Apply placement using shared spatial semantics.
        SpatialSnapshot::ApplyPosMode(node, t, posOverride, hasPos, posMode);

        // Notify and redraw
        obj->NotifyDependents(FOREVER, PART_ALL, REFMSG_CHANGE);
        ScriptHold::Redraw(t);

        json created = SpatialSnapshot::BuildCreateObjectResult(node, t, type, posOverride, hasPos, posMode);
        if (typedParams) created["params"] = readback;
        if (!warnings.empty()) created["warnings"] = warnings;
        return created.dump();
    });
}

// ── native:delete_objects ───────────────────────────────────────
std::string NativeHandlers::DeleteObjects(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);
        auto names = p.value("names", std::vector<std::string>{});
        auto handles = p.value("handles", std::vector<unsigned long long>{});
        bool dryRun = p.value("dry_run", false);
        if (names.empty() && handles.empty()) throw std::runtime_error("names or handles is required");

        Interface* ip = GetCOREInterface();
        json deleted = json::array();
        json notFound = json::array();
        std::set<INode*> seen;
        std::vector<INode*> targets;

        for (unsigned long long handle : handles) {
            INode* node = FindNodeByHandle(handle);
            if (node && seen.insert(node).second) {
                targets.push_back(node);
            } else if (!node) {
                notFound.push_back({{"handle", handle}});
            }
        }
        for (const auto& name : names) {
            std::vector<INode*> matches = CollectNodesByName(name);
            if (matches.empty()) {
                notFound.push_back(name);
                continue;
            }
            if (matches.size() > 1) {
                json candidates = json::array();
                for (INode* candidate : matches) {
                    candidates.push_back(NodeIdentityJson(candidate));
                }
                json hint = {
                    {"message", "Pass handles to disambiguate these object names."},
                    {"candidates", candidates},
                };
                throw std::runtime_error(StructuredErrorPayload(
                    "AMBIGUOUS",
                    "Ambiguous object name: " + name,
                    hint));
            }
            INode* node = matches[0];
            if (node && seen.insert(node).second) {
                targets.push_back(node);
            }
        }

        if (targets.empty()) {
            throw std::runtime_error(StructuredErrorPayload(
                "NOT_FOUND",
                "No object matched the requested names or handles; nothing was deleted.",
                {{"notFound", notFound}}));
        }

        // Resolve and validate every selector before the first mutation. This
        // both deduplicates matching handle/name selectors and prevents an
        // ambiguous later name from leaving a partially deleted scene.
        for (INode* node : targets) {
            deleted.push_back(NodeIdentityJson(node));
            if (!dryRun) ip->DeleteNode(node);
        }

        json result;
        result[dryRun ? "wouldDelete" : "deleted"] = deleted;
        result["notFound"] = notFound;
        result["dry_run"] = dryRun;
        result["message"] = std::string(dryRun ? "Would delete " : "Deleted ") +
            std::to_string(deleted.size()) + " objects";
        if (!notFound.empty()) {
            result["status"] = "partial";
            result["message"] = result["message"].get<std::string>() +
                " | " + std::to_string(notFound.size()) + " not found";
            result["warnings"] = json::array({std::to_string(notFound.size()) +
                " requested object(s) matched nothing and were skipped: " + JoinNames(notFound)});
        }
        return result.dump();
    });
}

// ── native:transform_object ────────────────────────────────────
std::string NativeHandlers::TransformObject(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);
        INode* node = ResolveNodeFromPayload(p);

        Interface* ip = GetCOREInterface();
        TimeValue t = ip->GetTime();
        std::string coordSys = p.value("coordinate_system", "world");

        bool didSomething = false;
        // Requested parts that change the transform, and those its
        // controllers ignored.
        int requested = 0;
        json ignored = json::array();
        const auto check = [&](const char* part, const Matrix3& before, bool nonTrivial) {
            if (!nonTrivial) return;
            ++requested;
            if (SameTransform(before, node->GetNodeTM(t))) ignored.push_back(IgnoredTransformPart(node, part));
        };

        // Move
        if (p.contains("move") && p["move"].type() == json::value_t::array && p["move"].size() == 3) {
            Point3 offset(p["move"][0].get<float>(), p["move"][1].get<float>(), p["move"][2].get<float>());
            Matrix3 tmAxis;  // identity by default in Max 2026
            const Matrix3 before = node->GetNodeTM(t);
            node->Move(t, tmAxis, offset, TRUE, TRUE, PIV_NONE, TRUE);
            check("move", before, offset != Point3(0, 0, 0));
            didSomething = true;
        }

        // Rotate
        if (p.contains("rotate") && p["rotate"].type() == json::value_t::array && p["rotate"].size() == 3) {
            const float rx = p["rotate"][0].get<float>();
            const float ry = p["rotate"][1].get<float>();
            const float rz = p["rotate"][2].get<float>();

            Matrix3 tmAxis;
            if (coordSys == "local") {
                tmAxis = node->GetNodeTM(t);
                tmAxis.NoTrans();
            }

            const Matrix3 before = node->GetNodeTM(t);
            node->Rotate(t, tmAxis, EulerDegreesToQuat(rx, ry, rz), TRUE, TRUE, PIV_NONE, TRUE);
            check("rotate", before, rx != 0.0f || ry != 0.0f || rz != 0.0f);
            didSomething = true;
        }

        // Scale
        if (p.contains("scale") && p["scale"].type() == json::value_t::array) {
            auto& sv = p["scale"];
            Point3 scaleVal;
            if (sv.size() == 1) {
                float s = sv[0].get<float>();
                scaleVal = Point3(s, s, s);
            } else if (sv.size() == 3) {
                scaleVal = Point3(sv[0].get<float>(), sv[1].get<float>(), sv[2].get<float>());
            } else {
                throw std::runtime_error("scale must be [s] or [x,y,z]");
            }
            Matrix3 tmAxis;
            const Matrix3 before = node->GetNodeTM(t);
            node->Scale(t, tmAxis, scaleVal, TRUE, TRUE, PIV_NONE, TRUE);
            check("scale", before, scaleVal != Point3(1, 1, 1));
            didSomething = true;
        }

        if (!didSomething) {
            json result = NodeIdentityJson(node);
            result["status"] = "noop";
            result["message"] = "No transform parameters provided.";
            result["warnings"] = json::array({
                "No move, rotate or scale was given, so the object was not transformed."});
            return result.dump();
        }

        if (requested > 0 && static_cast<int>(ignored.size()) == requested) {
            throw std::runtime_error(StructuredErrorPayload(
                "TRANSFORM_IGNORED",
                WideToUtf8(node->GetName()) + " did not move: its transform controllers ignored the edit "
                "(constraint, script or expression).",
                {{"ignored", ignored}, {"message", kTransformIgnoredAdvice}}));
        }
        ScriptHold::Redraw(t);

        json result = SpatialSnapshot::BuildSpatialSnapshot(node, t);
        result["message"] = "Transformed " + WideToUtf8(node->GetName());
        result["coordinateSystem"] = coordSys;
        if (!ignored.empty()) {
            result["status"] = "partial";
            result["ignored"] = ignored;
            result["warnings"] = json::array({"Part of the transform was ignored by the object's transform "
                                              "controllers (constraint, script or expression); see ignored."});
        }
        return result.dump();
    });
}

// ── native:select_objects ──────────────────────────────────────
std::string NativeHandlers::SelectObjects(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);

        Interface* ip = GetCOREInterface();
        bool selectAll = p.value("all", false);
        auto names = p.value("names", std::vector<std::string>{});
        std::string pattern = p.value("pattern", "");
        std::string className = p.value("class_name", "");

        auto selectionResult = [&](int selected, const std::string& message) {
            json result;
            result["selected"] = selected;
            result["selectionCount"] = ip->GetSelNodeCount();
            result["message"] = message;
            return result;
        };

        if (selectAll) {
            // Select all objects
            INode* root = ip->GetRootNode();
            std::vector<INode*> nodes;
            CollectNodes(root, nodes);
            ip->ClearNodeSelection(FALSE);
            for (INode* n : nodes) {
                ip->SelectNode(n, FALSE);
            }
            ScriptHold::Redraw(ip->GetTime());
            return selectionResult(static_cast<int>(nodes.size()),
                "Selected " + std::to_string(nodes.size()) + " objects").dump();
        }

        if (!names.empty()) {
            // Resolve every name first: a request that names only missing or
            // shared names fails and leaves the current selection untouched.
            const NamedNodes resolved = ResolveNodesByNames(names);
            const std::vector<INode*>& found = resolved.nodes;
            const json& notFound = resolved.notFound;
            if (found.empty()) ThrowUnresolvedNames(resolved, "the selection was not changed.");
            ip->ClearNodeSelection(FALSE);
            for (INode* node : found) ip->SelectNode(node, FALSE);
            ScriptHold::Redraw(ip->GetTime());
            json result = selectionResult(static_cast<int>(found.size()),
                "Selected " + std::to_string(found.size()) + " of " +
                std::to_string(names.size()) + " objects");
            result["notFound"] = notFound;
            if (!notFound.empty()) {
                result["status"] = "partial";
                result["warnings"].push_back(std::to_string(notFound.size()) +
                    " requested name(s) matched no object and were not selected: " + JoinNames(notFound));
            }
            AddAmbiguousNamesWarning(result, resolved.ambiguous);
            return result.dump();
        }

        if (!pattern.empty() || !className.empty()) {
            INode* root = ip->GetRootNode();
            std::vector<INode*> allNodes;
            CollectNodes(root, allNodes);

            ip->ClearNodeSelection(FALSE);
            int found = 0;
            for (INode* n : allNodes) {
                // Both filters apply when both are given.
                const bool match = (pattern.empty() || WildcardMatch(WideToUtf8(n->GetName()), pattern)) &&
                                   (className.empty() || NodeClassMatches(n, className));
                if (match) {
                    ip->SelectNode(n, FALSE);
                    found++;
                }
            }
            ScriptHold::Redraw(ip->GetTime());

            std::string desc = !pattern.empty() && !className.empty()
                ? ("matching \"" + pattern + "\" of class " + className)
                : !pattern.empty() ? ("matching \"" + pattern + "\"") : ("of class " + className);
            json result = selectionResult(found, "Selected " + std::to_string(found) + " objects " + desc);
            if (found == 0) {
                // The selection is still cleared so a later selection_only edit
                // cannot act on objects the caller did not ask for.
                result["status"] = "no_match";
                result["warnings"] = json::array({"No object " + desc +
                    "; the selection is now empty."});
            }
            return result.dump();
        }

        throw std::runtime_error("At least one parameter (names, pattern, class_name, or all) must be provided.");
    });
}

// ── native:set_visibility ──────────────────────────────────────
std::string NativeHandlers::SetVisibility(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);
        auto names = p.value("names", std::vector<std::string>{});
        std::string pattern = p.value("pattern", "");
        std::string action = p.value("action", "hide");

        if (names.empty() && pattern.empty()) {
            throw std::runtime_error("At least one of names or pattern must be provided.");
        }
        if (action != "hide" && action != "show" && action != "toggle" &&
            action != "freeze" && action != "unfreeze") {
            throw std::runtime_error("Unknown action: " + action +
                ". Use hide, show, toggle, freeze, or unfreeze.");
        }

        // Collect target nodes
        std::vector<INode*> targets;
        NamedNodes resolved;
        const json& notFound = resolved.notFound;
        if (!names.empty()) {
            resolved = ResolveNodesByNames(names);
            if (resolved.nodes.empty()) ThrowUnresolvedNames(resolved, "visibility was not changed.");
            targets = resolved.nodes;
        } else {
            targets = CollectNodesByPattern(pattern);
        }

        int count = 0;
        for (INode* node : targets) {
            if (action == "hide") {
                node->Hide(TRUE);
            } else if (action == "show") {
                node->Hide(FALSE);
            } else if (action == "toggle") {
                node->Hide(!node->IsHidden());
            } else if (action == "freeze") {
                node->Freeze(TRUE);
            } else {
                node->Freeze(FALSE);
            }
            count++;
        }

        ScriptHold::Redraw(GetCOREInterface()->GetTime());

        json result;
        result["action"] = action;
        result["count"] = count;
        result["message"] = action + ": " + std::to_string(count) + " objects";
        if (!names.empty()) result["notFound"] = notFound;
        if (!notFound.empty()) {
            result["status"] = "partial";
            result["warnings"].push_back(std::to_string(notFound.size()) +
                " requested name(s) matched no object and were skipped: " + JoinNames(notFound));
        } else if (count == 0) {
            result["status"] = "no_match";
            result["warnings"] = json::array({"No object matches pattern \"" + pattern +
                "\", so nothing was changed."});
        }
        AddAmbiguousNamesWarning(result, resolved.ambiguous);
        return result.dump();
    });
}

// Outermost closed group around a member. CloneNodes clones that whole group
// in place of the member, stacked on the original.
static INode* ClosedGroupAround(INode* node) {
    INode* closed = nullptr;
    if (!node->IsGroupMember()) return nullptr;
    for (INode* p = node->GetParentNode(); p && !p->IsRootNode(); p = p->GetParentNode()) {
        if (p->IsGroupHead() && !p->IsOpenGroupHead()) closed = p;
        if (!p->IsGroupMember()) break;
    }
    return closed;
}

// ── native:clone_objects (Pure SDK) ─────────────────────────────
std::string NativeHandlers::CloneObjects(const std::string& params, MCPBridgeGUP* gup) {
    return gup->GetExecutor().ExecuteSync([&params]() -> std::string {
        json p = json::parse(params, nullptr, false);
        auto names = p.value("names", std::vector<std::string>{});
        std::string mode = p.value("mode", "copy");
        auto offsetVec = p.value("offset", std::vector<float>{0.0f, 0.0f, 0.0f});
        if (p.contains("count") && !p["count"].is_number_integer())
            throw std::runtime_error("count must be an integer from 1 to 200");
        const int count = p.value("count", 1);
        if (count < 1 || count > 200)
            throw std::runtime_error("count must be an integer from 1 to 200");
        if (mode != "copy" && mode != "instance" && mode != "reference")
            throw std::runtime_error("mode must be copy, instance, or reference");
        if (offsetVec.size() != 3 || !std::isfinite(offsetVec[0]) ||
            !std::isfinite(offsetVec[1]) || !std::isfinite(offsetVec[2]))
            throw std::runtime_error("offset must contain three finite numbers");

        if (names.empty()) throw std::runtime_error("names is required");

        Interface* ip = GetCOREInterface();

        // Build INodeTab of source nodes
        INodeTab srcNodes;
        std::set<INode*> seenSources;
        json notFound = json::array();
        for (const auto& name : names) {
            const auto matches = CollectNodesByName(name);
            if (matches.size() > 1)
                throw std::runtime_error("Clone source is ambiguous: " + name);
            INode* node = matches.empty() ? nullptr : matches.front();
            if (node) {
                if (INode* group = ClosedGroupAround(node))
                    throw std::runtime_error("Clone source '" + name + "' is in closed group '" +
                        WideToUtf8(group->GetName()) + "'; Max would clone the whole group. Clone the group, "
                        "or open it with manage_groups to clone the member alone.");
                if (seenSources.insert(node).second) srcNodes.AppendNode(node);
            } else {
                notFound.push_back(name);
            }
        }

        if (srcNodes.Count() == 0) {
            throw std::runtime_error("No valid objects found to clone");
        }
        if (count > 1 && !notFound.empty())
            throw std::runtime_error("Every array source must exist before cloning");

        // Determine clone type
        CloneType ct = NODE_COPY;
        if (mode == "instance") ct = NODE_INSTANCE;
        else if (mode == "reference") ct = NODE_REFERENCE;

        // Clone
        Point3 offset(
            offsetVec.size() > 0 ? offsetVec[0] : 0.0f,
            offsetVec.size() > 1 ? offsetVec[1] : 0.0f,
            offsetVec.size() > 2 ? offsetVec[2] : 0.0f
        );
        INodeTab resultTarget;
        for (int step = 1; step <= count; ++step) {
            INodeTab batchSource, batchTarget;
            Point3 stepOffset = offset * static_cast<float>(step);
            if (!ip->CloneNodes(srcNodes, stepOffset, true,
                               ct, &batchSource, &batchTarget)) {
                // The dispatcher's native undo transaction rolls back all copies.
                throw std::runtime_error("CloneNodes failed");
            }
            for (int i = 0; i < batchTarget.Count(); ++i)
                resultTarget.AppendNode(batchTarget[i]);
        }

        // Build result
        json cloneNames = json::array();
        for (int i = 0; i < resultTarget.Count(); i++) {
            cloneNames.push_back(WideToUtf8(resultTarget[i]->GetName()));
        }

        ScriptHold::Redraw(ip->GetTime());

        json nodes = json::array();
        const TimeValue t = ip->GetTime();
        for (int i = 0; i < resultTarget.Count(); i++) {
            nodes.push_back(SpatialSnapshot::BuildSpatialSnapshot(resultTarget[i], t));
        }

        json result;
        result["cloned"] = cloneNames;
        result["notFound"] = notFound;
        result["count"] = count;
        result["nodes"] = nodes;
        result["space"] = SpatialSnapshot::SpaceJson();
        return result.dump();
    });
}
