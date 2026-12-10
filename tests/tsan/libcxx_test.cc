// Copyright 2026 The Android Open Source Project
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Two threads hand over an object whose reference count lives inside libc++
// (future.cpp and memory.cpp), not in its headers. The code is free of data
// races, but ThreadSanitizer can only tell when libc++ is instrumented as
// well: otherwise it does not see the atomic decrements that order the two
// threads, reports the free of the object as a data race and makes the test
// exit with an error.

#include <chrono>
#include <future>
#include <memory>
#include <thread>
#include <utility>

namespace {

constexpr int kRounds = 10;
// Delay the worker with sleep_for instead of a mutex or atomic barrier so no
// user-code synchronization can hide an uninstrumented libc++.
constexpr std::chrono::milliseconds kWorkerDelay(20);

// The state shared by a promise and its future is freed by the worker after
// the main thread stopped waiting for it.
void FreePromiseStateOnWorker() {
  std::promise<void> promise;
  std::future<void> future = promise.get_future();
  std::thread worker([promise = std::move(promise)]() mutable {
    std::this_thread::sleep_for(kWorkerDelay);
    // Move into a local so the promise is destroyed inside the lambda body
    // without allocating a new shared state.
    std::promise<void> last = std::move(promise);
  });
  future.wait_for(std::chrono::milliseconds(1));
  future = std::future<void>();
  worker.join();
}

// The control block of a shared_ptr is freed by the worker, which holds the
// last weak_ptr, after the main thread dropped the last shared_ptr.
void FreeControlBlockOnWorker() {
  std::shared_ptr<int> strong = std::make_shared<int>(0);
  std::thread worker([weak = std::weak_ptr<int>(strong)]() mutable {
    std::this_thread::sleep_for(kWorkerDelay);
    weak.reset();
  });
  strong.reset();
  worker.join();
}

}  // namespace

int main() {
  for (int i = 0; i < kRounds; ++i) {
    FreePromiseStateOnWorker();
    FreeControlBlockOnWorker();
  }
  return 0;
}
