#pragma once
// The visible edges of a scene, drawn as lines over a picture taken from the same place.
//
// Every triangle goes through a depth buffer with kSamples x kSamples samples a pixel, tile by
// tile and on every core. An edge is where two neighbouring samples lie on different objects, on
// one surface in front of another, or on faces that turn away from each other: what is hidden
// never shows, and a dense mesh costs samples, not lines. Where edges crowd so much that lines
// would fill the area (a rug's pile, far foliage), the outline of the whole area is drawn instead.
//
// No Max SDK here: mx_overlay.cpp hands over the meshes, native/tests/edge_raster_tests.cpp checks
// where the lines come out.
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <exception>
#include <limits>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

namespace EdgeRaster {

// A triangle as 3ds Max stores it (its Face): corners, smoothing groups, and the material id in the
// upper half of the flags.
struct Triangle {
    uint32_t corner[3];
    uint32_t smoothing;
    uint32_t flags;
};

// A mesh in its object's space, read where it lies. Placings of one mesh share it.
struct Mesh {
    const char* points = nullptr;  // three floats each
    size_t pointStride = 0;
    size_t pointCount = 0;
    const Triangle* triangles = nullptr;
    size_t triangleCount = 0;
    float low[3] = {}, high[3] = {};  // Draw fills these in

    const float* Point(uint32_t i) const { return reinterpret_cast<const float*>(points + size_t(i) * pointStride); }
};

struct Material {
    uint32_t key = 0;    // the same key looks the same
    bool clear = false;  // glass: what lies behind it is seen through it
};

// One placing of a mesh. Rows as in Matrix3: a point is x * row 0 + y * row 1 + z * row 2 + row 3.
struct Part {
    uint32_t mesh = 0;
    uint32_t node = 0;
    double world[4][3] = {};
    std::vector<Material> materials;  // by material id, wrapping around; at least one
};

struct Scene {
    std::vector<Mesh> meshes;
    std::vector<Part> parts;
    std::vector<uint8_t> wanted;  // by node: whether its edges are drawn. The others still hide what is behind them.
    std::vector<uint32_t> kin;    // by node: the first node of those it belongs together with, itself when alone
};

struct View {
    double eye[4][3] = {};     // world to camera, which looks along -z
    bool ortho = false;
    double kx = 1, ky = 1;     // half frames per unit of x / distance and y / distance (ortho: of x and y)
    double nearest = 1e-4, farthest = std::numeric_limits<double>::infinity();
    double left = 0, top = 0, right = 1, bottom = 1;  // the part of the frame drawn, in shares of it
    int width = 0, height = 0;                        // pixels it is drawn with
    double line = 1;                                  // line width, 1 for a picture seen at its own size
};

struct Report {
    std::vector<uint32_t> seen;  // by node: visible samples
    size_t triangles = 0;        // in view
    double sort = 0, raster = 0, draw = 0;  // seconds
};

constexpr int kSamples = 4;   // per pixel and axis
constexpr int kTile = 64;     // pixels
constexpr int kMargin = 12;   // samples around a tile, for what looks past its border
constexpr int kReach = 5;     // samples on each side that tell how a surface turns: a pixel and a quarter

// Runs work(0) to work(count - 1) on every core, this thread included. The others come from the
// process's thread pool: a thread started in 3ds Max is announced to every plugin, which takes
// longer than a whole step here.
template <class Work>
void Parallel(size_t count, Work&& work) {
    struct Shared {
        std::atomic<size_t> next{0};
        size_t count;
        Work& work;
        std::exception_ptr failure;
        std::mutex mutex;

        void Run() {
            try {
                for (size_t i; (i = next++) < count;) work(i);
            } catch (...) {
                next = count;
                std::lock_guard<std::mutex> lock(mutex);
                if (!failure) failure = std::current_exception();
            }
        }
    } shared{{}, count, work, {}, {}};
    const size_t threads = std::min<size_t>(count, std::max(1u, std::thread::hardware_concurrency()));
    PTP_WORK others = threads < 2 ? nullptr : CreateThreadpoolWork(
        [](PTP_CALLBACK_INSTANCE, void* context, PTP_WORK) { static_cast<Shared*>(context)->Run(); }, &shared, nullptr);
    for (size_t i = 1; others && i < threads; ++i) SubmitThreadpoolWork(others);
    shared.Run();
    if (others) {
        WaitForThreadpoolWorkCallbacks(others, TRUE);  // those that did not start have nothing left to do
        CloseThreadpoolWork(others);
    }
    if (shared.failure) std::rethrow_exception(shared.failure);
}

// Buffers that threads take turns with.
template <class T>
class Lent {
public:
    struct Return { Lent* owner; void operator()(T* t) const { std::lock_guard<std::mutex> lock(owner->mutex_); owner->free_.emplace_back(t); } };
    std::unique_ptr<T, Return> Take() {
        std::lock_guard<std::mutex> lock(mutex_);
        if (free_.empty()) return {new T, Return{this}};
        T* t = free_.back().release();
        free_.pop_back();
        return {t, Return{this}};
    }

private:
    std::mutex mutex_;
    std::vector<std::unique_ptr<T>> free_;
};

namespace detail {

struct Homogeneous { double x, y, distance; };
struct Screen { double x, y, depth; };  // in samples of the picture; depth grows towards the camera

// Object space to samples. A perspective depth is 1 / distance, which is linear across the
// picture, as an orthographic -distance is.
struct Projector {
    double x[4], y[4], z[4];
    bool ortho;

    Projector(const Part& part, const View& view) : ortho(view.ortho) {
        double q[4][3];
        for (int r = 0; r < 4; ++r)
            for (int c = 0; c < 3; ++c)
                q[r][c] = part.world[r][0] * view.eye[0][c] + part.world[r][1] * view.eye[1][c] +
                          part.world[r][2] * view.eye[2][c] + (r == 3 ? view.eye[3][c] : 0.0);
        const double sx = view.width * double(kSamples) / (view.right - view.left);
        const double sy = view.height * double(kSamples) / (view.bottom - view.top);
        for (int r = 0; r < 4; ++r) {
            const double w = ortho ? (r == 3 ? 1.0 : 0.0) : -q[r][2];
            x[r] = sx * ((0.5 - view.left) * w + 0.5 * view.kx * q[r][0]);
            y[r] = sy * ((0.5 - view.top) * w - 0.5 * view.ky * q[r][1]);
            z[r] = -q[r][2];
        }
    }
    Homogeneous At(const float* p) const {
        return {x[0] * p[0] + x[1] * p[1] + x[2] * p[2] + x[3], y[0] * p[0] + y[1] * p[1] + y[2] * p[2] + y[3],
                z[0] * p[0] + z[1] * p[1] + z[2] * p[2] + z[3]};
    }
    Screen On(const Homogeneous& h) const {
        if (ortho) return {h.x, h.y, -h.distance};
        const double r = 1.0 / h.distance;
        return {h.x * r, h.y * r, r};
    }
};

// What of a triangle lies between the clipping planes, as triangles on the picture.
template <class Take>
void Clipped(const Projector& to, const View& view, const Homogeneous (&h)[3], Take&& take) {
    int before = 0, past = 0;
    for (const auto& p : h) { before += p.distance < view.nearest; past += p.distance > view.farthest; }
    if (!before && !past) { take(to.On(h[0]), to.On(h[1]), to.On(h[2])); return; }
    if (before == 3 || past == 3) return;
    Homogeneous poly[5] = {h[0], h[1], h[2]}, cut[5];
    int n = 3;
    for (int plane = 0; plane < 2; ++plane) {
        if (!(plane ? past : before)) continue;
        const double at = plane ? view.farthest : view.nearest, sign = plane ? -1.0 : 1.0;
        int m = 0;
        for (int i = 0; i < n; ++i) {
            const Homogeneous &a = poly[i], &b = poly[(i + 1) % n];
            const bool ain = sign * (a.distance - at) >= 0, bin = sign * (b.distance - at) >= 0;
            if (ain) cut[m++] = a;
            if (ain != bin) {
                // From the nearer end, whichever way round the edge is: both its triangles are cut alike.
                const Homogeneous &p = a.distance < b.distance ? a : b, &q = a.distance < b.distance ? b : a;
                const double s = (at - p.distance) / (q.distance - p.distance);
                cut[m++] = {p.x + s * (q.x - p.x), p.y + s * (q.y - p.y), at};
            }
        }
        n = m;
        std::copy(cut, cut + n, poly);
    }
    for (int i = 2; i < n; ++i) take(to.On(poly[0]), to.On(poly[i - 1]), to.On(poly[i]));
}

inline int CeilWithin(double v, int low, int high) {
    if (!(v > low)) return low;
    if (v >= high) return high;
    const int i = int(v);
    return i + (v > i);
}

// The samples whose centres a triangle covers inside a box, as runs of a row. An edge is always
// walked from its upper end, so two triangles that share one leave no gap and no overlap.
template <class Take>
void Spans(Screen a, Screen b, Screen c, int x0, int y0, int x1, int y1, Take&& take) {
    auto before = [](const Screen& p, const Screen& q) { return p.y < q.y || (p.y == q.y && p.x < q.x); };
    if (before(b, a)) std::swap(a, b);
    if (before(c, b)) std::swap(b, c);
    if (before(b, a)) std::swap(a, b);
    const int first = CeilWithin(a.y - 0.5, y0, y1), last = CeilWithin(c.y - 0.5, y0, y1);
    if (first >= last) return;
    const double ac = (c.x - a.x) / (c.y - a.y);
    const double ab = b.y > a.y ? (b.x - a.x) / (b.y - a.y) : 0.0, bc = c.y > b.y ? (c.x - b.x) / (c.y - b.y) : 0.0;
    for (int y = first; y < last; ++y) {
        const double at = y + 0.5;
        double l = a.x + (at - a.y) * ac, r = at < b.y ? a.x + (at - a.y) * ab : b.x + (at - b.y) * bc;
        if (l > r) std::swap(l, r);
        const int from = CeilWithin(l - 0.5, x0, x1), to = CeilWithin(r - 0.5, x0, x1);
        if (from < to) take(y, from, to);
    }
}

// A triangle seen in a tile: its depth across the picture, its normal towards the camera.
struct Surface {
    double dx, dy, d0;
    float normal[3];
    uint32_t node, key, smoothing;

    double At(double x, double y) const { return dx * x + dy * y + d0; }
};

enum Kind : uint8_t { kNone = 0, kOutline = 1, kInner = 2, kCrease = 3, kMaybe = 4 };

// Where an edge crosses the grid of samples, in half samples of the picture.
struct Point {
    uint16_t x, y;
    uint32_t node : 30, kind : 2;
    uint32_t other;  // the object it touches there, or the same one
};

struct Reference { uint32_t part, triangle; };

struct Tile {
    std::vector<Point> points;
};

// One layer of a tile: the nearest surface at each sample.
struct Layer {
    int width = 0, height = 0;
    std::vector<float> depth;
    std::vector<uint32_t> surface;  // index into surfaces, 0 for none
    std::vector<Surface> surfaces;
    std::vector<uint8_t> across, down;  // Kind between a sample and the next one
    std::vector<float> turns;

    void Clear(int w, int h) {
        width = w;
        height = h;
        depth.assign(size_t(w) * h, -std::numeric_limits<float>::infinity());
        surface.assign(size_t(w) * h, 0);
        surfaces.assign(1, Surface{});
    }
};

class Renderer {
public:
    Renderer(const Scene& scene, const View& view, uint8_t* rgb, Report& report)
        : scene_(scene), view_(view), rgb_(rgb), report_(report),
          columns_((view.width + kTile - 1) / kTile), rows_((view.height + kTile - 1) / kTile),
          unit_(1.0 / (view.width * double(kSamples)) * (view.right - view.left) * 2.0 / view.kx) {
        FindEye();
    }

    void Run() {
        using Clock = std::chrono::steady_clock;
        auto lap = [last = Clock::now()]() mutable {
            const auto now = Clock::now();
            const double s = std::chrono::duration<double>(now - last).count();
            last = now;
            return s;
        };
        Sort();
        report_.sort = lap();
        const size_t tiles = size_t(columns_) * rows_;
        tiles_.resize(tiles);
        crowd_.assign(size_t(view_.width) * view_.height, 0);
        front_.assign(size_t(view_.width) * view_.height, Front{});
        seen_ = std::vector<std::atomic<uint32_t>>(scene_.wanted.size());
        Parallel(tiles, [&](size_t i) { Raster(int(i % columns_), int(i / columns_)); });
        jobs_.clear();
        report_.seen.assign(seen_.begin(), seen_.end());
        report_.raster = lap();
        FindFillets();
        DropSpecks();
        FindTangles();
        FindCrowds();
        Parallel(tiles, [&](size_t i) { Compose(int(i % columns_), int(i / columns_)); });
        report_.draw = lap();
    }

private:
    static constexpr uint32_t kNobody = 0xffffffffu;

    // What a pixel shows at its centre, glass aside.
    struct Front {
        uint32_t node = kNobody;
        int16_t normal[3] = {};
        uint16_t edge = 0;  // 1: an edge before the next pixel, 2: before the one below, 4: an outline in it
    };

    // Where the camera stands, or for an orthographic one the way it looks, in world space.
    void FindEye() {
        const auto& e = view_.eye;
        const double a[3][3] = {{e[0][0], e[1][0], e[2][0]}, {e[0][1], e[1][1], e[2][1]}, {e[0][2], e[1][2], e[2][2]}};
        const double b[3] = {ortho() ? 0 : -e[3][0], ortho() ? 0 : -e[3][1], ortho() ? -1 : -e[3][2]};
        auto det = [](const double (&m)[3][3]) {
            return m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) +
                   m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]);
        };
        const double whole = det(a);
        for (int i = 0; i < 3; ++i) {
            double m[3][3];
            for (int r = 0; r < 3; ++r)
                for (int c = 0; c < 3; ++c) m[r][c] = c == i ? b[r] : a[r][c];
            eye_[i] = whole != 0 ? det(m) / whole : 0;
        }
    }
    bool ortho() const { return view_.ortho; }

    // ---- which triangles touch which tile

    // Triangles of one part, next to each other.
    struct Stretch { uint32_t part; size_t from, to; };
    struct Bins { std::vector<std::vector<Reference>> solid, clear; };  // by tile

    bool InView(const Part& part, const Projector& to) const {
        const Mesh& mesh = scene_.meshes[part.mesh];
        int out[6] = {};
        const double w = view_.width * double(kSamples), h = view_.height * double(kSamples);
        for (int i = 0; i < 8; ++i) {
            const float p[3] = {i & 1 ? mesh.high[0] : mesh.low[0], i & 2 ? mesh.high[1] : mesh.low[1],
                                i & 4 ? mesh.high[2] : mesh.low[2]};
            const Homogeneous q = to.At(p);
            const double at = ortho() ? 1.0 : q.distance;
            out[0] += q.x < 0;
            out[1] += q.y < 0;
            out[2] += q.x > w * at;
            out[3] += q.y > h * at;
            out[4] += q.distance < view_.nearest;
            out[5] += q.distance > view_.farthest;
        }
        return std::none_of(out, out + 6, [](int n) { return n == 8; });
    }

    void Sort() {
        // A few shares per core, never tiny. A part costs about as much as some hundred triangles.
        constexpr size_t kPart = 200;
        size_t total = 0;
        for (const Part& part : scene_.parts) total += kPart + scene_.meshes[part.mesh].triangleCount;
        const size_t share = std::max<size_t>(1 << 14, total / 200);
        size_t filled = share;
        for (uint32_t i = 0; i < scene_.parts.size(); ++i) {
            const Part& part = scene_.parts[i];
            projectors_.emplace_back(part, view_);
            const size_t count = scene_.meshes[part.mesh].triangleCount;
            if (!count || !InView(part, projectors_.back())) continue;
            for (size_t at = 0; at < count;) {
                if (filled >= share) { jobs_.emplace_back(); filled = 0; }
                const size_t to = std::min(count, at + share - filled);
                jobs_.back().push_back({i, at, to});
                filled += kPart + to - at;
                at = to;
            }
        }
        bins_.resize(jobs_.size());
        std::atomic<size_t> kept{0};
        Parallel(jobs_.size(), [&](size_t j) {
            Bins& bins = bins_[j];
            bins.solid.resize(size_t(columns_) * rows_);
            bins.clear.resize(size_t(columns_) * rows_);
            size_t n = 0;
            for (const Stretch& stretch : jobs_[j]) n += SortStretch(stretch, bins);
            kept += n;
        });
        report_.triangles = kept;
    }

    size_t SortStretch(const Stretch& stretch, Bins& bins) {
        const Part& part = scene_.parts[stretch.part];
        const Mesh& mesh = scene_.meshes[part.mesh];
        const Projector& to = projectors_[stretch.part];
        const int width = view_.width * kSamples, height = view_.height * kSamples, side = kTile * kSamples;
        size_t kept = 0;
        for (size_t t = stretch.from; t < stretch.to; ++t) {
            const Triangle& tri = mesh.triangles[t];
            const Homogeneous h[3] = {to.At(mesh.Point(tri.corner[0])), to.At(mesh.Point(tri.corner[1])),
                                      to.At(mesh.Point(tri.corner[2]))};
            int x0 = width, y0 = height, x1 = 0, y1 = 0;
            Clipped(to, view_, h, [&](const Screen& a, const Screen& b, const Screen& c) {
                x0 = std::min(x0, CeilWithin(std::min({a.x, b.x, c.x}) - 0.5, 0, width));
                y0 = std::min(y0, CeilWithin(std::min({a.y, b.y, c.y}) - 0.5, 0, height));
                x1 = std::max(x1, CeilWithin(std::max({a.x, b.x, c.x}) - 0.5, 0, width));
                y1 = std::max(y1, CeilWithin(std::max({a.y, b.y, c.y}) - 0.5, 0, height));
            });
            if (x0 >= x1 || y0 >= y1) continue;  // off the picture, or between the samples
            ++kept;
            auto& into = part.materials[(tri.flags >> 16) % part.materials.size()].clear ? bins.clear : bins.solid;
            const int c0 = std::max(0, x0 - kMargin) / side, c1 = std::min(columns_ - 1, (x1 - 1 + kMargin) / side);
            const int r0 = std::max(0, y0 - kMargin) / side, r1 = std::min(rows_ - 1, (y1 - 1 + kMargin) / side);
            for (int r = r0; r <= r1; ++r)
                for (int c = c0; c <= c1; ++c)
                    into[size_t(r) * columns_ + c].push_back({stretch.part, uint32_t(t)});
        }
        return kept;
    }

    // ---- the nearest surface at each sample

    void Fill(Layer& layer, const std::vector<Reference>& references, int left, int top) {
        for (const Reference& ref : references) {
            const Part& part = scene_.parts[ref.part];
            const Mesh& mesh = scene_.meshes[part.mesh];
            const Projector& to = projectors_[ref.part];
            const Triangle& tri = mesh.triangles[ref.triangle];
            const Homogeneous h[3] = {to.At(mesh.Point(tri.corner[0])), to.At(mesh.Point(tri.corner[1])),
                                      to.At(mesh.Point(tri.corner[2]))};
            Clipped(to, view_, h, [&](Screen a, Screen b, Screen c) {
                for (Screen* p : {&a, &b, &c}) { p->x -= left; p->y -= top; }
                const double area = (b.x - a.x) * (c.y - a.y) - (c.x - a.x) * (b.y - a.y);
                if (!(std::abs(area) > 1e-12)) return;
                const double dx = ((b.depth - a.depth) * (c.y - a.y) - (c.depth - a.depth) * (b.y - a.y)) / area;
                const double dy = ((c.depth - a.depth) * (b.x - a.x) - (b.depth - a.depth) * (c.x - a.x)) / area;
                const double d0 = a.depth - dx * a.x - dy * a.y;
                const double low = std::min({a.depth, b.depth, c.depth}), high = std::max({a.depth, b.depth, c.depth});
                uint32_t index = 0;
                Spans(a, b, c, 0, 0, layer.width, layer.height, [&](int y, int from, int to) {
                    float* depth = &layer.depth[size_t(y) * layer.width];
                    uint32_t* surface = &layer.surface[size_t(y) * layer.width];
                    double d = dx * (from + 0.5) + dy * (y + 0.5) + d0;
                    for (int x = from; x < to; ++x, d += dx) {
                        const double at = std::clamp(d, low, high);
                        // Faces in one plane: the first stays, all over.
                        if (at <= depth[x] + 2e-6 * std::abs(at)) continue;
                        if (!index) {
                            index = uint32_t(layer.surfaces.size());
                            layer.surfaces.push_back(Describe(part, mesh, tri, dx, dy, d0));
                        }
                        depth[x] = float(at);
                        surface[x] = index;
                    }
                });
            });
        }
    }

    Surface Describe(const Part& part, const Mesh& mesh, const Triangle& tri, double dx, double dy, double d0) const {
        double p[3][3];
        for (int i = 0; i < 3; ++i) {
            const float* v = mesh.Point(tri.corner[i]);
            for (int c = 0; c < 3; ++c)
                p[i][c] = v[0] * part.world[0][c] + v[1] * part.world[1][c] + v[2] * part.world[2][c] + part.world[3][c];
        }
        double u[3], v[3], way[3], n[3];
        for (int c = 0; c < 3; ++c) {
            u[c] = p[1][c] - p[0][c];
            v[c] = p[2][c] - p[0][c];
            way[c] = ortho() ? eye_[c] : p[0][c] - eye_[c];
        }
        n[0] = u[1] * v[2] - u[2] * v[1];
        n[1] = u[2] * v[0] - u[0] * v[2];
        n[2] = u[0] * v[1] - u[1] * v[0];
        double size = std::sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2]);
        if (n[0] * way[0] + n[1] * way[1] + n[2] * way[2] > 0) size = -size;
        Surface s{dx, dy, d0, {}, part.node, part.materials[(tri.flags >> 16) % part.materials.size()].key, tri.smoothing};
        for (int c = 0; c < 3; ++c) s.normal[c] = size != 0 ? float(n[c] / size) : 0.0f;
        return s;
    }

    // ---- edges between samples

    // Whether two surfaces meet between two neighbouring samples, or lie so close there that
    // nothing shows between them. x, y: the first sample; ax, ay: the step to the second.
    bool Meet(const Surface& a, const Surface& b, double x, double y, int ax, int ay) const {
        const double at0 = a.At(x, y) - b.At(x, y), at1 = a.At(x + ax, y + ay) - b.At(x + ax, y + ay);
        if ((at0 <= 0) != (at1 <= 0)) return true;
        const double depth = a.At(x, y), sample = ortho() ? unit_ : std::abs(depth) * unit_;
        const double slope = std::max(std::abs(ax ? a.dx : a.dy), std::abs(ax ? b.dx : b.dy));
        return std::min(std::abs(at0), std::abs(at1)) <= 4 * sample + slope;
    }

    static float Dot(const float* a, const float* b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

    Kind Between(const Layer& layer, size_t i, size_t step, int x, int y, int ax, int ay, bool specks) const {
        const uint32_t ia = layer.surface[i], ib = layer.surface[i + step];
        if (ia == ib) return kNone;
        const Surface &a = layer.surfaces[ia], &b = layer.surfaces[ib];
        if (ia && ib && a.node == b.node && a.key == b.key) {
            if (Meet(a, b, x + 0.5, y + 0.5, ax, ay)) return kMaybe;
        } else if (ia && ib && a.key == b.key && Meet(a, b, x + 0.5, y + 0.5, ax, ay)) {
            // Two parts side by side in one plane and one material: nothing to see there. Nor of a
            // bevel between them that is no wider than two samples, or it would show here and there.
            if (Dot(a.normal, b.normal) > 0.998f) return kNone;
            const int at = ax ? x : y, count = ax ? layer.width : layer.height;
            if (at >= 2 && at + 3 < count) {
                const Surface &before = layer.surfaces[layer.surface[i - 2 * step]], &after = layer.surfaces[layer.surface[i + 3 * step]];
                if (before.node == a.node && after.node == b.node && before.key == a.key && after.key == b.key &&
                    Dot(before.normal, after.normal) > 0.998f && Meet(before, after, x + 0.5, y + 0.5, ax, ay)) return kNone;
            }
        }
        // A single sample that saw through a crack, or the tip of something thinner than a sample.
        if (specks) {
            const uint32_t before = layer.surface[i - step], after = layer.surface[i + 2 * step];
            if (Same(layer, before, ib, x - 0.5 * ax + 0.5, y - 0.5 * ay + 0.5, ax, ay) ||
                Same(layer, ia, after, x + 0.5 * ax + 0.5, y + 0.5 * ay + 0.5, ax, ay)) return kNone;
        }
        return ia && ib && a.node == b.node ? kInner : kOutline;
    }
    bool Same(const Layer& layer, uint32_t ia, uint32_t ib, double x, double y, int ax, int ay) const {
        if (ia == ib) return true;
        if (!ia || !ib) return false;
        const Surface &a = layer.surfaces[ia], &b = layer.surfaces[ib];
        return a.node == b.node && Meet(a, b, x, y, ax, ay);
    }

    void FindEdges(Layer& layer) const {
        const int w = layer.width, h = layer.height;
        layer.across.assign(size_t(w) * h, kNone);
        layer.down.assign(size_t(w) * h, kNone);
        for (int y = 0; y < h; ++y)
            for (int x = 0; x < w; ++x) {
                const size_t i = size_t(y) * w + x;
                if (x + 1 < w && layer.surface[i] != layer.surface[i + 1])
                    layer.across[i] = Between(layer, i, 1, x, y, 1, 0, x > 0 && x + 2 < w);
                if (y + 1 < h && layer.surface[i] != layer.surface[i + w])
                    layer.down[i] = Between(layer, i, w, x, y, 0, 1, y > 0 && y + 2 < h);
            }
        for (int y = 0; y < h; ++y) FindCreases(layer, layer.across, size_t(y) * w, 1, w);
        for (int x = 0; x < w; ++x) FindCreases(layer, layer.down, size_t(x), w, h);
    }

    // Creases along one line of samples: where the surface turns the most within a pixel or so,
    // sharply enough to show as an edge. A bevel is one line, not several or none.
    void FindCreases(Layer& layer, std::vector<uint8_t>& kinds, size_t start, size_t step, int count) const {
        std::vector<float>& turns = layer.turns;
        turns.assign(count, 0.0f);
        bool any = false;
        for (int s = 0; s + 1 < count; ++s) {
            uint8_t& kind = kinds[start + s * step];
            if (kind != kMaybe) continue;
            const Surface &a = layer.surfaces[layer.surface[start + s * step]],
                          &b = layer.surfaces[layer.surface[start + (s + 1) * step]];
            if (Dot(a.normal, b.normal) > 0.99999f) { kind = kNone; continue; }
            const float turn = Turn(layer, kinds, start, step, count, s);
            if (turn > 0) { turns[s] = turn; any = true; }
        }
        for (int s = 0; s + 1 < count; ++s) {
            uint8_t& kind = kinds[start + s * step];
            if (kind != kMaybe) continue;
            bool most = any && turns[s] > 0;
            for (int k = 1; most && k < kReach; ++k)
                most = (s < k || std::abs(turns[s - k]) < turns[s]) && (s + k >= count || turns[s + k] <= turns[s]);
            turns[s] = most ? -1.0f : turns[s];
        }
        for (int s = 0; s + 1 < count; ++s) {
            uint8_t& kind = kinds[start + s * step];
            if (kind == kMaybe) kind = turns[s] < 0 ? kCrease : kNone;
        }
    }

    // How far the surface turns around the step after sample s, as 1 - cosine; 0 when it is no edge.
    float Turn(const Layer& layer, const std::vector<uint8_t>& kinds, size_t start, size_t step, int count, int s) const {
        const Surface &a = layer.surfaces[layer.surface[start + s * step]],
                      &b = layer.surfaces[layer.surface[start + (s + 1) * step]];
        float left[3] = {}, right[3] = {};
        for (int k = 0; k < kReach && s - k >= 0; ++k) {
            if (k && (kinds[start + (s - k) * step] == kOutline || kinds[start + (s - k) * step] == kInner)) break;
            const float* n = layer.surfaces[layer.surface[start + (s - k) * step]].normal;
            for (int c = 0; c < 3; ++c) left[c] += n[c];
        }
        for (int k = 0; k < kReach && s + 1 + k < count; ++k) {
            if (k && (kinds[start + (s + k) * step] == kOutline || kinds[start + (s + k) * step] == kInner)) break;
            const float* n = layer.surfaces[layer.surface[start + (s + 1 + k) * step]].normal;
            for (int c = 0; c < 3; ++c) right[c] += n[c];
        }
        const float size = std::sqrt(Dot(left, left) * Dot(right, right));
        if (size <= 0) return 0;
        const float turn = 1 - Dot(left, right) / size, here = 1 - Dot(a.normal, b.normal);
        // Faces that share a smoothing group are shaded as one round surface: a single facet
        // edge does not show unless it is steep, a turn over several faces (a bevel) does.
        float least = kHard;
        if (a.smoothing & b.smoothing) least = here > 0.7f * turn ? kFacet : kSoft;
        return turn > least ? turn : 0;
    }
    static constexpr float kHard = 0.0937f, kSoft = 0.234f, kFacet = 0.53f;  // 25, 40 and 62 degrees

    // ---- one tile

    void Raster(int column, int row) {
        const auto lent = layers_.Take();
        Layer &solid = lent->first, &clear = lent->second;
        const int side = kTile * kSamples;
        const int x0 = column * side, y0 = row * side;
        const int x1 = std::min(x0 + side, view_.width * kSamples), y1 = std::min(y0 + side, view_.height * kSamples);
        const int left = x0 - kMargin, top = y0 - kMargin, w = x1 - x0 + 2 * kMargin, h = y1 - y0 + 2 * kMargin;
        const size_t tile = size_t(row) * columns_ + column;
        bool any = false, glass = false;
        for (const Bins& bins : bins_) { any |= !bins.solid[tile].empty(); glass |= !bins.clear[tile].empty(); }
        if (!any && !glass) return;

        solid.Clear(w, h);
        for (Bins& bins : bins_) Fill(solid, bins.solid[tile], left, top);
        FindEdges(solid);
        if (glass) {
            clear.Clear(w, h);
            for (Bins& bins : bins_) Fill(clear, bins.clear[tile], left, top);
            for (size_t i = 0; i < clear.surface.size(); ++i)
                if (clear.surface[i] && clear.depth[i] <= solid.depth[i]) clear.surface[i] = 0;
            FindEdges(clear);
        }
        for (Bins& bins : bins_) {
            std::vector<Reference>().swap(bins.solid[tile]);
            std::vector<Reference>().swap(bins.clear[tile]);
        }

        Tile& out = tiles_[tile];
        Counts counts;
        for (int y = kMargin; y < h - kMargin; ++y)
            for (int x = kMargin; x < w - kMargin; ++x) {
                const size_t i = size_t(y) * w + x;
                if (solid.surface[i]) counts.Add(solid.surfaces[solid.surface[i]].node);
                if (glass && clear.surface[i]) counts.Add(clear.surfaces[clear.surface[i]].node);
                const int px = (left + x) / kSamples, py = (top + y) / kSamples;
                uint8_t& crowd = crowd_[size_t(py) * view_.width + px];
                for (int layer = 0; layer < (glass ? 2 : 1); ++layer) {
                    const Layer& from = layer ? clear : solid;
                    if (from.across[i]) Emit(from, layer ? &solid : nullptr, i, 1, left, top, x, y, 1, 0, from.across[i], out, crowd);
                    if (from.down[i]) Emit(from, layer ? &solid : nullptr, i, w, left, top, x, y, 0, 1, from.down[i], out, crowd);
                }
                if ((x - kMargin) % kSamples == kSamples / 2 && (y - kMargin) % kSamples == kSamples / 2 && solid.surface[i]) {
                    const Surface& s = solid.surfaces[solid.surface[i]];
                    Front& front = front_[size_t(py) * view_.width + px];
                    front.node = s.node;
                    for (int c = 0; c < 3; ++c) front.normal[c] = int16_t(s.normal[c] * 32767.0f);
                    for (int k = 0; k < kSamples; ++k) {
                        if (solid.across[i + k]) front.edge |= 1;
                        if (solid.down[i + size_t(k) * w]) front.edge |= 2;
                    }
                }
            }
        counts.Flush(seen_);
    }

    // Samples a node covers, gathered in runs.
    struct Counts {
        std::vector<std::pair<uint32_t, uint32_t>> all;
        void Add(uint32_t node) {
            if (all.empty() || all.back().first != node) {
                for (auto& entry : all)
                    if (entry.first == node) { std::swap(entry, all.back()); ++all.back().second; return; }
                all.emplace_back(node, 0u);
            }
            ++all.back().second;
        }
        void Flush(std::vector<std::atomic<uint32_t>>& seen) const {
            for (const auto& entry : all) seen[entry.first] += entry.second;
        }
    };

    void Emit(const Layer& layer, const Layer* solid, size_t i, size_t step, int left, int top, int x, int y, int ax, int ay,
              uint8_t kind, Tile& out, uint8_t& crowd) {
        const uint32_t ia = layer.surface[i], ib = layer.surface[i + step];
        const Surface &a = layer.surfaces[ia], &b = layer.surfaces[ib];
        uint32_t node, other;
        if (ia && ib) {
            const double mx = x + 0.5 + 0.5 * ax, my = y + 0.5 + 0.5 * ay;
            const bool nearer = a.At(mx, my) >= b.At(mx, my), meet = kind == kOutline && Meet(a, b, x + 0.5, y + 0.5, ax, ay);
            node = nearer ? a.node : b.node;
            other = !meet ? node : nearer ? b.node : a.node;
        } else {
            const Surface& s = ia ? a : b;
            // Glass that ends behind something solid: the edge is the solid thing's, and drawn there.
            // Where the two meet, as on a floor, it is the glass's too.
            if (solid) {
                const size_t beyond = ia ? i + step : i;
                const double bx = x + 0.5 + (ia ? ax : 0), by = y + 0.5 + (ia ? ay : 0);
                if (solid->surface[beyond] && solid->depth[beyond] >= s.At(bx, by) &&
                    !Meet(solid->surfaces[solid->surface[beyond]], s, x + 0.5, y + 0.5, ax, ay)) return;
            }
            node = other = s.node;
        }
        if (!scene_.wanted[node]) {
            if (!scene_.wanted[other]) return;
            std::swap(node, other);
        }
        if (crowd < 255) ++crowd;
        if (kind == kOutline) front_[size_t(&crowd - crowd_.data())].edge |= 4;
        out.points.push_back({uint16_t(2 * (left + x) + 1 + ax), uint16_t(2 * (top + y) + 1 + ay), node, kind, other});
    }

    // ---- rounded edges

    // The middle of each fillet some pixels wide between two flat faces, as one crease: a table top's
    // rounded edge shows in a photo as a line. A round thing's facets are no such edge.
    void FindFillets() {
        Parallel(size_t(rows_), [&](size_t band) { FindFillets(int(band), false); });
        Parallel(size_t(columns_), [&](size_t band) { FindFillets(int(band), true); });
    }

    // Along the rows of one band of tiles, or down the columns of one.
    void FindFillets(int band, bool down) {
        const int length = down ? view_.height : view_.width, lines = down ? view_.width : view_.height;
        std::vector<float> before, now;
        for (int line = std::max(0, band * kTile - 1); line < std::min(lines, (band + 1) * kTile); ++line) {
            now.clear();
            const Front* front = &front_[down ? size_t(line) : size_t(line) * view_.width];
            FilletsOn(front, down ? size_t(view_.width) : 1, length, down ? 2 : 1, now);
            if (line >= band * kTile)
                for (float at : now) {
                    // Joined to the line before, so a slanting one has no steps.
                    float from = at;
                    for (float b : before) if (std::abs(b - at) < 1.6f && std::abs(b - at) < (from == at ? 1.6f : std::abs(from - at))) from = b;
                    const Front& f = front[size_t(at) * (down ? size_t(view_.width) : 1)];
                    if (!scene_.wanted[f.node]) continue;
                    for (int k = 0; k < kSamples; ++k) {
                        const float share = (k + 0.5f) / kSamples, along = from + (at - from) * share, across = line - 0.5f + share;
                        const int a = std::clamp(int(along * 2 * kSamples), 1, length * 2 * kSamples - 1);
                        const int b = std::clamp(int(across * 2 * kSamples), 1, lines * 2 * kSamples - 1);
                        const int x = down ? b : a, y = down ? a : b;
                        uint8_t& crowd = crowd_[size_t(y - 1) / (2 * kSamples) * view_.width + (x - 1) / (2 * kSamples)];
                        if (crowd < 255) ++crowd;
                        tiles_[down ? size_t(at) / kTile * columns_ + band : size_t(band) * columns_ + size_t(at) / kTile]
                            .points.push_back({uint16_t(x), uint16_t(y), f.node, kCrease, f.node});
                    }
                }
            std::swap(before, now);
        }
    }

    void FilletsOn(const Front* front, size_t step, int length, int edge, std::vector<float>& out) const {
        const int gap = std::max(3, int(std::lround(3 * view_.line))), widest = int(std::lround(9 * view_.line));
        auto at = [&](int i) -> const Front& { return front[size_t(i) * step]; };
        auto dot = [&](int i, int k) {
            const int16_t *a = at(i).normal, *b = at(k).normal;
            return (float(a[0]) * b[0] + float(a[1]) * b[1] + float(a[2]) * b[2]) / (32767.0f * 32767.0f);
        };
        for (int start = 0; start < length;) {
            int end = start + 1;  // of one surface without an edge on it
            while (end < length && at(end).node == at(start).node && !(at(end - 1).edge & edge)) ++end;
            if (at(start).node != kNobody) {
                int flat = start;  // since when the surface is flat
                for (int i = start; i + 1 < end;) {
                    if (dot(i, i + 1) > 0.99996f) { ++i; continue; }
                    int last = i;  // of the bend: turns closer together than gap belong to one
                    for (int k = i + 1; k + 1 < end && k - last <= gap; ++k)
                        if (dot(k, k + 1) <= 0.99996f) last = k;
                    const int width = last - i, rest = std::max(gap, width / 2);
                    if (width && width <= widest && dot(i, last + 1) < 0.82f && i - flat >= rest && end - last - 2 >= rest) {
                        auto lean = [&](int k) { return dot(k, i) - dot(k, last + 1); };
                        for (int k = i; k <= last; ++k)
                            if (lean(k) > 0 && lean(k + 1) <= 0) {
                                out.push_back(k + 0.5f + lean(k) / (lean(k) - lean(k + 1)));
                                break;
                            }
                    }
                    flat = last + 1;
                    i = last + 1;
                }
            }
            start = end;
        }
    }

    // Hands take(group) each set of linked pixels that enough(group, extent) says no to; extent: how far
    // it reaches across or down, in pixels.
    // linked(i, n): whether two neighbouring pixels belong together; a pixel not linked to itself is in no set.
    template <class Linked, class Enough, class Take>
    void EachSmall(bool diagonals, Linked&& linked, Enough&& enough, Take&& take) const {
        const int w = view_.width, h = view_.height;
        std::vector<uint8_t> known(size_t(w) * h);  // 1: looked at, 2: part of a big set
        std::vector<size_t> group;
        for (size_t i = 0; i < known.size(); ++i) {
            if (known[i] || !linked(i, i)) continue;
            group.assign(1, i);
            known[i] = 1;
            bool big = false;
            int left = w, right = 0, top = h, bottom = 0;
            for (size_t at = 0; at < group.size() && !big; ++at) {
                const size_t here = group[at];
                const int x = int(here % w), y = int(here / w);
                left = std::min(left, x);
                right = std::max(right, x);
                top = std::min(top, y);
                bottom = std::max(bottom, y);
                for (int dy = -1; dy <= 1; ++dy)
                    for (int dx = -1; dx <= 1; ++dx) {
                        if ((!dx && !dy) || (dx && dy && !diagonals)) continue;
                        if (x + dx < 0 || x + dx >= w || y + dy < 0 || y + dy >= h) continue;
                        const size_t n = size_t(y + dy) * w + x + dx;
                        if (known[n] == 1 || !linked(here, n)) continue;
                        if (known[n] == 2) { big = true; continue; }
                        known[n] = 1;
                        group.push_back(n);
                    }
                big |= enough(group, 1 + std::max(right - left, bottom - top));
            }
            if (big) for (size_t n : group) known[n] = 2;
            else take(group);
        }
    }

    // Edges that reach nowhere, touching no others. A short outline is some small thing's, a short
    // crease only a dent.
    void DropSpecks() {
        const int any = int(std::lround(4 * view_.line)), crease = int(std::lround(25 * view_.line));
        EachSmall(true, [&](size_t i, size_t n) { return crowd_[i] && crowd_[n]; },
                  [&](const std::vector<size_t>& group, int extent) {
                      return extent >= crease || (extent >= any && std::any_of(group.begin(), group.end(), [&](size_t i) { return front_[i].edge & 4; }));
                  },
                  [&](const std::vector<size_t>& group) { for (size_t i : group) crowd_[i] = 0; });
    }

    // ---- where lines would only fill the area

    static constexpr int kBand = 64;  // rows or columns a core takes at a time

    // The mean of a picture over a box around each pixel, as far as the box lies in it.
    static std::vector<float> Blurred(const std::vector<float>& from, int w, int h, int radius) {
        std::vector<float> across(from.size()), out(from.size());
        Parallel(size_t(h + kBand - 1) / kBand, [&](size_t band) {
            for (int y = int(band) * kBand; y < std::min(h, int(band + 1) * kBand); ++y) {
                const float* row = &from[size_t(y) * w];
                double sum = 0;
                for (int x = -radius; x < w; ++x) {
                    if (x + radius < w) sum += row[x + radius];
                    if (x - radius - 1 >= 0) sum -= row[x - radius - 1];
                    if (x >= 0) across[size_t(y) * w + x] = float(sum / (std::min(w - 1, x + radius) - std::max(0, x - radius) + 1));
                }
            }
        });
        Parallel(size_t(w + kBand - 1) / kBand, [&](size_t band) {
            const int x0 = int(band) * kBand, x1 = std::min(w, x0 + kBand);
            double sum[kBand] = {};
            for (int y = -radius; y < h; ++y) {
                const double rows = std::min(h - 1, y + radius) - std::max(0, y - radius) + 1;
                for (int x = x0; x < x1; ++x) {
                    if (y + radius < h) sum[x - x0] += across[size_t(y + radius) * w + x];
                    if (y - radius - 1 >= 0) sum[x - x0] -= across[size_t(y - radius - 1) * w + x];
                    if (y >= 0) out[size_t(y) * w + x] = float(sum[x - x0] / rows);
                }
            }
        });
        return out;
    }

    // How dense the lines are around each pixel, and how much of that is a tangle: a carving's lines
    // run every way and only blur the photo, as many of a ribbed wall's run one way and read well.
    void FindTangles() {
        const int w = view_.width, h = view_.height, radius = std::max(2, int(std::lround(6 * view_.line)));
        const size_t size = size_t(w) * h;
        std::vector<float> field(size);
        for (size_t i = 0; i < size; ++i) field[i] = crowd_[i] * (1.0f / kSamples);
        density_ = Blurred(field, w, h, radius);
        field = Blurred(field, w, h, 1);
        // The structure tensor: how far the slopes around a pixel agree in direction.
        std::vector<float> along(size), across(size), both(size);
        Parallel(size_t(rows_), [&](size_t band) {
            for (int y = std::max(1, int(band) * kTile); y < std::min(h - 1, int(band + 1) * kTile); ++y)
                for (int x = 1; x + 1 < w; ++x) {
                    const size_t i = size_t(y) * w + x;
                    const float gx = field[i + 1] - field[i - 1], gy = field[i + w] - field[i - w];
                    along[i] = gx * gx;
                    across[i] = gy * gy;
                    both[i] = gx * gy;
                }
        });
        along = Blurred(along, w, h, radius);
        across = Blurred(across, w, h, radius);
        both = Blurred(both, w, h, radius);
        tangle_.assign(size, 0.0f);
        Parallel(size_t(rows_), [&](size_t band) {
            for (size_t i = band * kTile * w; i < std::min(size, (band + 1) * kTile * w); ++i) {
                const float sum = along[i] + across[i], apart = along[i] - across[i];
                if (sum <= 0) continue;
                const float agree = std::sqrt(apart * apart + 4 * both[i] * both[i]) / sum;
                tangle_[i] = Smooth(0.2f, 0.4f, density_[i] * float(view_.line)) * (1 - Smooth(0.6f, 0.85f, agree));
            }
        });
    }

    void FindCrowds() {
        const int w = view_.width, h = view_.height;
        const size_t size = size_t(w) * h, kinds = scene_.wanted.size();
        std::vector<float> field(size);

        // Nodes that belong together count as one: a plant's leaves, or all placings of one tuft.
        // They are a crowd when their own edges are many and cut what one sees of them into tiny
        // pieces, and there is a lot of it. Ribs, bars and small things are none.
        const float area = float(view_.line * view_.line);
        std::vector<uint32_t> tiny(kinds);
        auto edge = [&](size_t i, size_t n) {
            const size_t first = std::min(i, n), step = std::max(i, n) - first;
            return step && (front_[first].edge & (step == 1 ? 1 : 2));
        };
        EachSmall(false, [&](size_t i, size_t n) { return front_[i].node != kNobody && front_[n].node != kNobody && !edge(i, n); },
                  [&](const std::vector<size_t>& group, int) { return group.size() >= 50 * area; },
                  [&](const std::vector<size_t>& group) { for (size_t i : group) ++tiny[front_[i].node]; });
        std::vector<double> share(kinds), seen(kinds), pieces(kinds);
        std::vector<uint32_t> covers(kinds), length(kinds);
        std::vector<uint32_t> here;
        for (int row = 0; row < rows_; ++row)
            for (int column = 0; column < columns_; ++column) {
                here.clear();
                auto count = [&](std::vector<uint32_t>& of, uint32_t node) {
                    const uint32_t kin = scene_.kin[node];
                    if (!covers[kin] && !length[kin]) here.push_back(kin);
                    ++of[kin];
                };
                for (int y = row * kTile; y < std::min(h, (row + 1) * kTile); ++y)
                    for (int x = column * kTile; x < std::min(w, (column + 1) * kTile); ++x)
                        if (const uint32_t node = front_[size_t(y) * w + x].node; node != kNobody) count(covers, node);
                for (const Point& p : tiles_[size_t(row) * columns_ + column].points) count(length, p.node);
                for (uint32_t kin : here) {
                    share[kin] += covers[kin] * (length[kin] * view_.line / kSamples / (covers[kin] + 1000 * area));
                    seen[kin] += covers[kin];
                    covers[kin] = length[kin] = 0;
                }
            }
        for (size_t n = 0; n < kinds; ++n) pieces[scene_.kin[n]] += tiny[n];
        crowded_.assign(kinds, 0);
        bool any = false;
        for (size_t n = 0; n < kinds; ++n) {
            const uint32_t kin = scene_.kin[n];
            if (seen[kin] && share[kin] / seen[kin] * pieces[kin] / seen[kin] > kCrowded) { crowded_[n] = 1; any = true; }
        }
        mass_.clear();
        if (!any) return;
        for (size_t i = 0; i < size; ++i) field[i] = front_[i].node != kNobody && crowded_[front_[i].node] ? 1.0f : 0.0f;
        // Gaps one sees through it, and tufts apart from it, are not worth a line.
        for (const float value : {0.0f, 1.0f})
            EachSmall(true, [&](size_t i, size_t n) { return field[i] == value && field[n] == value; },
                      [&](const std::vector<size_t>& group, int) { return group.size() >= 200 * area; },
                      [&](const std::vector<size_t>& group) { for (size_t i : group) field[i] = 1 - value; });
        const int radius = std::max(1, int(std::lround(2.5 * view_.line)));
        mass_ = Blurred(Blurred(field, w, h, radius), w, h, radius);
    }
    static constexpr double kCrowded = 0.2;  // pixels of line per pixel of area, times the share in tiny pieces

    // ---- the picture

    static float Smooth(float from, float to, float v) {
        const float s = std::clamp((v - from) / (to - from), 0.0f, 1.0f);
        return s * s * (3 - 2 * s);
    }

    void Compose(int column, int row) {
        const int w = view_.width, h = view_.height;
        // With a pixel around the tile, for the gaps closed below.
        const int x0 = std::max(0, column * kTile - 1), y0 = std::max(0, row * kTile - 1);
        const int x1 = std::min(w, (column + 1) * kTile + 1), y1 = std::min(h, (row + 1) * kTile + 1);
        const float line = float(view_.line), reach = 2.6f * line + 0.5f;
        const int cells = (x1 - x0) * (y1 - y0);
        const auto lent = strokes_.Take();
        auto& nearest = lent->kind;
        for (auto& n : nearest) n.assign(cells, 1e9f);
        lent->core.assign(cells, 0.0f);
        lent->dark.assign(cells, 0.0f);
        for (int r = std::max(0, row - 1); r <= std::min(rows_ - 1, row + 1); ++r)
            for (int c = std::max(0, column - 1); c <= std::min(columns_ - 1, column + 1); ++c)
                for (const Point& p : tiles_[size_t(r) * columns_ + c].points) {
                    if (!crowded_.empty() && (crowded_[p.node] || crowded_[p.other])) continue;
                    const float px = p.x * (0.5f / kSamples), py = p.y * (0.5f / kSamples);
                    if (!crowd_[size_t(p.y - 1) / (2 * kSamples) * w + (p.x - 1) / (2 * kSamples)]) continue;
                    const int fx = std::max(x0, int(std::ceil(px - 0.5f - reach))), tx = std::min(x1 - 1, int(std::floor(px - 0.5f + reach)));
                    const int fy = std::max(y0, int(std::ceil(py - 0.5f - reach))), ty = std::min(y1 - 1, int(std::floor(py - 0.5f + reach)));
                    float* to = nearest[p.kind - 1].data();
                    for (int y = fy; y <= ty; ++y)
                        for (int x = fx; x <= tx; ++x) {
                            const float ex = x + 0.5f - px, ey = y + 0.5f - py, d = ex * ex + ey * ey;
                            float& at = to[(y - y0) * (x1 - x0) + x - x0];
                            if (d < at) at = d;
                        }
                }
        for (int y = y0; y < y1; ++y)
            for (int x = x0; x < x1; ++x) {
                const int cell = (y - y0) * (x1 - x0) + x - x0;
                const size_t i = size_t(y) * w + x;
                const float outline = std::sqrt(nearest[0][cell]), inner = std::sqrt(nearest[1][cell]), crease = std::sqrt(nearest[2][cell]);
                float mass = 1e9f;
                if (!mass_.empty() && mass_[i] > 0 && mass_[i] < 1) mass = MassEdge(x, y);
                if (std::min({outline, inner, crease, mass}) > reach) continue;
                // Thinner where there are many, so the photo shows between them.
                const float width = line * (1 - 0.45f * Smooth(0.12f, 0.35f, density_[i] * line)), clear = 1 - tangle_[i];
                float &core = lent->core[cell], &dark = lent->dark[cell];
                auto stroke = [&](float d, float half, float strength) {
                    core = std::max(core, strength * std::clamp(half * width + 0.5f - d, 0.0f, 1.0f));
                    dark = std::max(dark, strength * std::clamp((half + 1.1f) * width + 0.5f - d, 0.0f, 1.0f));
                };
                stroke(outline, 0.75f, 0.4f + 0.6f * clear);
                stroke(inner, 0.6f, clear);
                const float strong = std::min(outline, inner);
                stroke(crease, 0.45f, 0.85f * clear * Smooth(1.0f * line, 2.2f * line, strong));
                stroke(mass, 0.75f, Smooth(1.5f * line, 2.5f * line, strong));
            }
        for (int y = row * kTile; y < std::min(h, (row + 1) * kTile); ++y)
            for (int x = column * kTile; x < std::min(w, (column + 1) * kTile); ++x) {
                const int cell = (y - y0) * (x1 - x0) + x - x0;
                if (lent->dark[cell] <= 0) continue;
                // Two lines a hair apart are one: the gap between them would only flicker along them.
                float core = lent->core[cell];
                if (core > 0.2f) {
                    if (x > x0 && x + 1 < x1) core = std::max(core, std::min(lent->core[cell - 1], lent->core[cell + 1]));
                    if (y > y0 && y + 1 < y1) core = std::max(core, std::min(lent->core[cell - (x1 - x0)], lent->core[cell + (x1 - x0)]));
                }
                Paint(rgb_ + 3 * (size_t(y) * w + x), core, lent->dark[cell]);
            }
    }

    // Pixels to the border of the crowded areas.
    float MassEdge(int x, int y) const {
        const int w = view_.width, h = view_.height;
        auto at = [&](int px, int py) { return mass_[size_t(std::clamp(py, 0, h - 1)) * w + std::clamp(px, 0, w - 1)]; };
        const float gx = 0.5f * (at(x + 1, y) - at(x - 1, y)), gy = 0.5f * (at(x, y + 1) - at(x, y - 1));
        const float slope = std::sqrt(gx * gx + gy * gy);
        return slope > 0.02f ? std::abs(at(x, y) - 0.5f) / slope : 1e9f;
    }

    static void Paint(uint8_t* rgb, float core, float dark) {
        static constexpr float kLine[3] = {0, 240, 255}, kCasing[3] = {6, 14, 22};
        for (int c = 0; c < 3; ++c) {
            float v = rgb[c];
            v += (kCasing[c] - v) * 0.5f * dark;
            v += (kLine[c] - v) * core;
            rgb[c] = uint8_t(std::clamp(v + 0.5f, 0.0f, 255.0f));
        }
    }

    const Scene& scene_;
    const View& view_;
    uint8_t* rgb_;
    Report& report_;
    int columns_, rows_;
    double unit_;    // the size of a sample, per unit of distance (ortho: in scene units)
    double eye_[3] = {};
    struct Strokes {
        std::vector<float> kind[3];     // squared distance to the closest edge of a kind
        std::vector<float> core, dark;  // how much of the pixel the line and its dark rim cover
    };
    Lent<std::pair<Layer, Layer>> layers_;
    Lent<Strokes> strokes_;
    std::vector<Projector> projectors_;
    std::vector<std::vector<Stretch>> jobs_;
    std::vector<Bins> bins_;
    std::vector<Tile> tiles_;
    std::vector<uint8_t> crowd_;     // by pixel: edge points in it
    std::vector<Front> front_;       // by pixel
    std::vector<std::atomic<uint32_t>> seen_;
    std::vector<float> density_, tangle_, mass_;  // by pixel
    std::vector<uint8_t> crowded_;   // by node
};

}  // namespace detail

// Draws the edges into width x height RGB bytes.
inline Report Draw(Scene& scene, const View& view, uint8_t* rgb) {
    Report report;
    Parallel(scene.meshes.size(), [&](size_t i) {
        Mesh& mesh = scene.meshes[i];
        for (size_t p = 0; p < mesh.pointCount; ++p) {
            const float* v = mesh.Point(uint32_t(p));
            for (int c = 0; c < 3; ++c) {
                mesh.low[c] = p ? std::min(mesh.low[c], v[c]) : v[c];
                mesh.high[c] = p ? std::max(mesh.high[c], v[c]) : v[c];
            }
        }
    });
    detail::Renderer(scene, view, rgb, report).Run();
    return report;
}

}  // namespace EdgeRaster
