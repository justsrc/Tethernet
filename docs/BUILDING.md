# Building from source

## Requirements

* **macOS 13.3 Ventura or later** for the C++ library and `tethernet-cli`. CMake enforces this minimum because `std::format` floating-point formatting depends on `libc++` `std::to_chars` availability annotations.
* **macOS 14 Sonoma or later and full Xcode** to build `Tethernet.app`.
* **Xcode Command Line Tools** with Apple Clang C++23 support.
* **CMake 3.24 or later** and **libusb 1.0**:

```bash
brew install libusb cmake
```

The CMake build uses the default Unix Makefiles generator.

## Building the CLI and shared library

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build -j
```

This produces `build/bin/tethernet-cli`, `build/bin/tethernet_tests`, `build/bin/tethernet_bench`, and `build/lib/libtethernet.dylib`.

## Building the GUI

Building `Tethernet.app` requires full Xcode on top of the C++ build directory above:

```bash
cmake --build build --target gui
open dist/Tethernet.app
```

The `gui` target runs [build-gui.sh](../gui/Scripts/build-gui.sh), builds the Swift targets with SwiftPM, embeds `libtethernet.dylib`, `libusb`, and the helper payload under `Contents/Library/HelperTools/`, and ad-hoc signs `dist/Tethernet.app`.

To install or uninstall the privileged helper from a source checkout in Terminal instead of using the in-app prompt:

```bash
sudo ./gui/Scripts/install-helper.sh
sudo ./gui/Scripts/uninstall-helper.sh
```

During Swift development, you can also run SwiftPM directly against a built C++ library directory:

```bash
TETHERNET_LIB_DIR="$PWD/build/lib" swift build --package-path gui
```

Running the bare executable produced by `swift build` skips `.app` bundle assembly, so in-app helper installation directs you to `./gui/Scripts/install-helper.sh`.

## CMake options

| Option | Default | Description |
| --- | --- | --- |
| `TETHERNET_BUILD_TESTS` | `ON` | Build the C++ unit test executable. |
| `TETHERNET_BUILD_BENCHMARKS` | `ON` | Build the benchmark executable. |
| `TETHERNET_BUILD_SHARED_LIB` | `ON` | Build `libtethernet.dylib` required by the GUI and C ABI consumers. |
| `TETHERNET_WARNINGS_AS_ERRORS` | `OFF` | Treat compiler warnings as errors via `-Werror`. |
| `TETHERNET_NATIVE_ARCH` | `OFF` | Pass `-mcpu=native`. The resulting binary is not portable across CPUs. |
| `TETHERNET_ENABLE_LTO` | `OFF` | Enable link-time optimization. |
| `TETHERNET_ENABLE_ASAN` | `OFF` | Enable AddressSanitizer. Cannot be combined with `TETHERNET_ENABLE_TSAN`. |
| `TETHERNET_ENABLE_UBSAN` | `OFF` | Enable UndefinedBehaviorSanitizer with `-fno-sanitize-recover=undefined`. |
| `TETHERNET_ENABLE_TSAN` | `OFF` | Enable ThreadSanitizer. Required to validate lock-free queues and data-path concurrency. |

## Running tests

### Standard C++ unit tests

The C++ test suite runs offline using loopback and mock backends and needs neither root nor a connected USB device:

```bash
ctest --test-dir build --output-on-failure
```

### ThreadSanitizer

Validate the lock-free `SpscRing` and `FrameRing` queues and the multi-threaded bridge under ThreadSanitizer:

```bash
cmake -S . -B build-tsan -DTETHERNET_ENABLE_TSAN=ON
cmake --build build-tsan -j
ctest --test-dir build-tsan --output-on-failure
```

### AddressSanitizer and UndefinedBehaviorSanitizer

```bash
cmake -S . -B build-asan \
  -DTETHERNET_ENABLE_ASAN=ON \
  -DTETHERNET_ENABLE_UBSAN=ON
cmake --build build-asan -j
UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
  ctest --test-dir build-asan --output-on-failure
```

### Root `feth` and BPF tests

The `net.feth` test suite skips cleanly without root so unprivileged CI and local runs pass. To exercise real `if_fake` pair creation, ARP loopback, and BPF read and write paths:

```bash
sudo sysctl -w net.link.fake.hwcsum=0
sudo env TETHERNET_ROOT_TESTS=1 ctest --test-dir build -V -R 'net\.'
```

Do not run the full `all` or `capi.*` suites as root, because the C API permission tests verify non-root `TN_ERR_PERMISSION` failures.

### Swift GUI unit tests

```bash
TETHERNET_LIB_DIR="$PWD/build/lib" swift test --package-path gui
```

This runs `TethernetIPCTests` and `TethernetUIModelTests` without root or UI interaction.

## Benchmarks

Build in `Release` mode with all sanitizers disabled:

```bash
cmake -S . -B build-rel -DCMAKE_BUILD_TYPE=Release
cmake --build build-rel -j
./build-rel/bin/tethernet_bench
```

Run with `sudo` to include the `feth` and BPF link-layer cases.

## Formatting and linting

* **Markdown.** Lint documentation files with `markdownlint-cli2` against [.markdownlint.jsonc](../.markdownlint.jsonc).
* **C++ formatting.** CI checks modified lines against `.clang-format` using `.github/scripts/clang-format-diff.py`.
* **Developer notes.** See [AGENTS.md](../AGENTS.md) for verified environment constraints, build conventions, and known pitfalls.
