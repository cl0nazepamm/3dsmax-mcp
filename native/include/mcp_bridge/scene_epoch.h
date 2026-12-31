#pragma once

// How often 3ds Max replaced the scene (open, reset, new, fetch). Handles kept
// from an earlier scene are told apart by it. Any thread.
namespace SceneEpoch {

void Start();
void Stop();

unsigned long long Current();
// For a replacement 3ds Max sends no notification of.
void Replaced();

}  // namespace SceneEpoch
