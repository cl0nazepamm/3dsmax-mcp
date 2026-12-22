#pragma once
// "#rrggbb" is the color a screen shows (sRGB, as in CSS, Blender or a color
// picker). Color parameters hold scene-linear values in the rendering space, so
// a hex color is converted on its way in. Numbers are written as they are given.
#include <max.h>
#include <gamma.h>
#include <maxversion.h>
#if MAX_PRODUCT_YEAR_NUMBER >= 2024
#include <ColorManagement/IColorPipelineMgr.h>
#endif

#include <algorithm>
#include <array>
#include <cmath>
#include <memory>

namespace SceneColor {

inline float Decoded(float x) { return x <= 0.04045f ? x / 12.92f : std::pow((x + 0.055f) / 1.055f, 2.4f); }
inline float Encoded(float x) {
    x = std::clamp(x, 0.0f, 1.0f);
    return x <= 0.0031308f ? x * 12.92f : 1.055f * std::pow(x, 1.0f / 2.4f) - 0.055f;
}

// Whether 3ds Max shows color values as they are stored: color management off.
inline bool Unmanaged() {
#if MAX_PRODUCT_YEAR_NUMBER >= 2024
    if (auto* manager = MaxSDK::ColorManagement::IColorPipelineMgr::GetInstance())
        return manager->GetColorPipelineMode() == MaxSDK::ColorManagement::ColorPipelineMode::kUNMANAGED;
#endif
    return !gammaMgr.IsEnabled();
}

// Linear sRGB to the rendering space, or back. Nothing in a mode or a config without such a pipeline: the two are
// then taken as the same space.
#if MAX_PRODUCT_YEAR_NUMBER >= 2024
inline std::unique_ptr<MaxSDK::ColorManagement::IColorPipeline> LinearPipeline(bool toRendering) {
    auto* manager = MaxSDK::ColorManagement::IColorPipelineMgr::GetInstance();
    if (!manager) return nullptr;
#if MAX_PRODUCT_YEAR_NUMBER >= 2025
    return toRendering ? manager->GetPipeline_LinSRGBToRenderingSpace() : manager->GetPipeline_RenderingSpaceToLinSRGB();
#else
    const auto* settings = manager->Settings();
    if (!settings) return nullptr;
    const MSTR linear(_T("scene-linear Rec.709-sRGB"));  // as the configs 3ds Max 2024 ships call it
    const MSTR rendering = settings->GetCurrentRenderingColorSpace();
    return toRendering ? manager->GetPipeline(linear, rendering) : manager->GetPipeline(rendering, linear);
#endif
}
#endif

// The parameter value of a screen color, each channel 0-1.
inline std::array<float, 3> FromScreen(float r, float g, float b) {
    if (Unmanaged()) return {r, g, b};
    Color linear(Decoded(r), Decoded(g), Decoded(b));
#if MAX_PRODUCT_YEAR_NUMBER >= 2024
    if (auto pipeline = LinearPipeline(true))
        if (auto converter = pipeline->GetColorConverter<Color, Color>()) linear = converter->ConvertColor(linear);
#endif
    return {linear.r, linear.g, linear.b};
}

// The screen color of a parameter value, each channel clipped to 0-1.
inline std::array<float, 3> ToScreen(float r, float g, float b) {
    if (Unmanaged()) return {std::clamp(r, 0.0f, 1.0f), std::clamp(g, 0.0f, 1.0f), std::clamp(b, 0.0f, 1.0f)};
    Color linear(r, g, b);
#if MAX_PRODUCT_YEAR_NUMBER >= 2024
    if (auto pipeline = LinearPipeline(false))
        if (auto converter = pipeline->GetColorConverter<Color, Color>()) linear = converter->ConvertColor(linear);
#endif
    return {Encoded(linear.r), Encoded(linear.g), Encoded(linear.b)};
}

} // namespace SceneColor
