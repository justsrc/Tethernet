# AGENTS.md

Shared working memory for contributors and agents working on Tethernet. Update the relevant section when build rules, platform constraints, or invariants change, and keep pitfall numbers `1` through `26` in Section 7 fixed because source comments and CI scripts cite them by number.

## 1. Summary and pre-edit rules

Tethernet is a macOS user-space RNDIS driver bridging USB RNDIS devices over `libusb` to a paired `feth` and BPF interface. It builds `tethernet-cli`, the `libtethernet.dylib` C ABI library, `Tethernet.app`, and the root LaunchDaemon `com.tethernet.helper`.

Read the relevant design document before changing code in that subsystem:

* **Core, RNDIS, net, or USB C++ modules.** Read [docs/DESIGN.md](docs/DESIGN.md) for architecture and threading invariants, and [docs/RNDIS-PROTOCOL.md](docs/RNDIS-PROTOCOL.md) for wire-format offsets and state transitions.
* **GUI, XPC, C ABI, or `Runtime` threading.** Read [docs/GUI-ARCHITECTURE.md](docs/GUI-ARCHITECTURE.md) and [docs/GUI-SPIKE.md](docs/GUI-SPIKE.md) before modifying `gui/`, `src/capi/`, `include/tethernet/capi/tethernet_c.h`, or `Runtime` teardown ordering so Mach-O re-signing, `cp -a` symlink packaging, authorization re-checking, `tn_session` member destruction order, and macOS 26 window and sidebar behavior stay intact.
* **Local asset folders.** Leave `docs/icon_resources/` and `draft_icons/` untouched, untracked, and outside `.gitignore` unless asked otherwise.

Jump to [Section 6](#6-build-test-and-lint-commands) for build, test, and lint commands.

## 2. Platform and ABI invariants

### 2.1 Toolchain and Apple Silicon

| Constraint | Value or rule | Where enforced |
| --- | --- | --- |
| Minimum CMake | `3.24` using the default Unix Makefiles generator | `CMakeLists.txt` |
| C++ standard | C++23 required for `std::expected`, `std::byteswap`, `std::format`, `jthread`, `stop_token`, `latch`, and `counting_semaphore` | `CMakeLists.txt` |
| Deployment floor | `TETHERNET_MIN_MACOS_VERSION` enforces `13.3` for `libc++` `std::to_chars` float formatting; leave `CMAKE_OSX_DEPLOYMENT_TARGET` unset locally so builds match Homebrew `libusb` | `CMakeLists.txt` |
| Cache line alignment | Apple Silicon reports `hw.cachelinesize` as `128`; Apple `libc++` defines `std::hardware_destructive_interference_size` as `256` and constructive interference size as `64`, so `kCacheLineSize` is hardcoded to `128` | [cache.h](include/tethernet/common/cache.h) |
| Data-path scheduling | Data-path threads request `USER_INTERACTIVE` QoS to favor Apple Silicon performance cores | `src/common/scheduling.cc` |
| Microarchitecture flags | `-mcpu=native` stays `OFF` by default so binaries run across Apple Silicon generations | `cmake/Optimizations.cmake` |

### 2.2 libusb and Android hardware quirks

* `cmake/FindLibUSB.cmake` locates `include/libusb-1.0` via `pkg-config`, with Homebrew and `/usr/local` fallbacks, and links `IOKit`, `CoreFoundation`, and `Security`.
* Unprivileged processes can call `libusb_open`, claim RNDIS interfaces, and exchange USB transfers. Only `feth` creation and `/dev/bpf*` access require root, so `tethernet-cli --list` stays unprivileged.
* On macOS, `libusb_kernel_driver_active()` returning `1` indicates only an IOKit match rather than exclusive ownership. Attempt `libusb_claim_interface()` directly instead of skipping when `kernel_driver_active` is `1`; `AppleUserECMData` matches `0a/00/00` while claiming succeeds, whereas CDC-ACM `02/02/01` and HID `03/00/00` fail with `LIBUSB_ERROR_ACCESS`. Communication interfaces on `02/02/ff` match no built-in macOS driver.
* Android USB tethering commonly uses wireless RNDIS descriptors at `e0/01/03` with `MaxPacketsPerMessage > 1`, randomizes the device MAC on every session, and phone-side `/proc/net/dev` `rx_errs` on `rndis0` can increment during valid traffic. Never persist the RNDIS MAC as a stable device identifier, and diagnose TX drops using Tethernet's own counters rather than phone-side `rx_errs`.

### 2.3 Darwin BPF

* Darwin lacks zero-copy BPF ioctls such as `BIOCSETZBUF`, `BIOCGETZMAX`, and `BIOCROTZBUF`. Tethernet uses classic BPF with `BIOCIMMEDIATE=1` and a dedicated blocking `read()` thread instead of `kqueue`, avoiding one `kevent()` syscall per batch.
* Darwin has no `/dev/bpf` clone node. Open `/dev/bpf0` upward up to `debug.bpf_maxdevices` at `256`, skipping `EBUSY` and stopping at `ENOENT`. `/dev/bpf*` nodes use mode `0600` owned by `root:wheel`, and macOS has no `access_bpf` group.
* [darwin_abi.h](include/tethernet/net/darwin_abi.h) declares private BPF ioctls removed from public SDK headers in macOS 26: `BIOCSBATCHWRITE` at `0x8004428f` for macOS 14 and newer with per-frame fallback on macOS 13, `BIOCSNOTSTAMP` at `0x80044291`, and `BIOCSDIRECTION` at `0x8004428a`.
* Call `BIOCSBLEN` and `BIOCSHDRCMPLT=1` before `BIOCSETIF`. `debug.bpf_bufsize_cap` clamps requests at `33554432` bytes via `_IOWR` without failing even when `sysctl debug.bpf_maxbufsize` reports `524288` bytes, so always allocate `read()` buffers using the written-back size to avoid `EINVAL`.
* Iterate capture records by `bh_hdrlen` aligned with `BPF_WORDALIGN`, not `sizeof(struct bpf_hdr)`, which is `20` bytes on LP64.
* With `BIOCSHDRCMPLT=1`, each written frame must stay within interface MTU plus `BPF_WRITE_LEEWAY` of `18` bytes. `BIOCSRTIMEOUT` uses 10 ms tick resolution at `kern.clockrate` `hz=100`, and `{0, 0}` blocks indefinitely.

### 2.4 Darwin feth

* Creating `feth` interfaces and calling `SIOCSDRVSPEC` at `0x8028697b` requires root. Unprivileged creation fails with `Operation not permitted`.
* [darwin_abi.h](include/tethernet/net/darwin_abi.h) defines `IfDrv` at `40` bytes and `FethRequest` at `160` bytes with `32` zeroed reserved bytes plus a `128`-byte union, checked via `static_assert`. Kernel `SET_PEER` returns `EINVAL` or `EPERM` unless `ifd_len >= 160`, all 32 reserved bytes are zero, both names refer to unpaired `feth` devices, and the caller is root.
* Host frames sent on `feth0` arrive as input on `feth1`, and frames written via BPF to `feth1` enter `feth0` without looping back when `BIOCSSEESENT=0` sets `BPF_D_IN`. One BPF descriptor on `feth1` handles both directions, and `BIOCPROMISC` is unnecessary.
* Both `feth0` and `feth1` must carry `IFF_UP` or `bpfwrite` returns `ENETDOWN`. The kernel snapshots `hwcsum`, `fcs`, `tso_support`, `lro`, `trailer_length`, `separate_frame_header`, and `max_mtu` during `feth_clone_create()`, so `VerifyFethSysctls()` checks for zero offload flags before creation.
* Tethernet assigns `OID_802_3_PERMANENT_ADDRESS` to `feth0` before bringing interfaces up and leaves `feth1` with its kernel-assigned address to prevent IPv6 link-local DAD collisions.
* Interface names cap at `IFNAMSIZ` `16` bytes, default `net.link.fake.max_mtu` is `2048`, and `ipconfig set feth0 DHCP` and `NONE` manage configuration because `networksetup` rejects interfaces lacking an IOKit node in `SCNetworkInterface`.

### 2.5 Offline tests

Automated unit tests and `tethernet_bench` run against mock control, data, and loopback backends without a physical USB device or root privileges. Root `net.feth` tests skip unless `TETHERNET_ROOT_TESTS=1` is set as root.

## 3. Repository layout

```text
Tethernet/
├── .clang-format              Google-based C++ formatting, 100 columns
├── .clang-tidy                Static analysis and identifier naming rules
├── .github/
│   ├── actions/               Composite action minting short-lived tap tokens
│   ├── scripts/               Vendored clang-format-diff.py and ci-scope.py path classifier
│   ├── workflows/             tests, build, lint, codeql, bench, release, pre-release, update-tap
│   └── dependabot.yml         Weekly action updates and merge rules
├── .markdownlint.jsonc        Markdownlint configuration
├── AGENTS.md                  Contributor and agent working memory
├── CMakeLists.txt             Top-level build definition, C++23, macOS 13.3 floor
├── CONTRIBUTORS.md            Contributor credits
├── LICENSE                    MIT license text
├── README.md                  Project overview and quick start
├── THIRD_PARTY_NOTICES.md     libusb LGPL-2.1 and doctest MIT notices
├── benchmarks/                In-tree microbenchmarks and tethernet_bench target
├── cmake/                     LibUSB discovery, warnings, sanitizers, optimizations, symbol allowlist
├── docs/                      GUI, CLI, building, troubleshooting, design, protocol, and licenses
├── gui/
│   ├── Package.swift          SwiftPM targets and -platform_version macos 14.0.0 26.5.0 flag
│   ├── Resources/             App-Info.plist, AppIcon.icns, com.tethernet.helper.plist
│   ├── Scripts/               build-gui.sh, install-helper.sh, uninstall-helper.sh
│   ├── Sources/CTethernet/    Module map with symlinked C ABI header
│   ├── Sources/TethernetIPC/  XPC protocol, Codable models, authorization, L10n string tables
│   ├── Sources/TethernetUIModel/  Testable SidebarPage and ButtonTurn models
│   ├── Sources/TethernetCore/ Swift wrapper around libtethernet
│   ├── Sources/TethernetHelper/  Root LaunchDaemon helper
│   ├── Sources/TethernetApp/  SwiftUI views, AppModel, and MainWindowManager
│   └── Tests/                 TethernetIPCTests and TethernetUIModelTests
├── include/tethernet/         Public C++ headers and C ABI declarations
│   ├── common/messages.def    X-macro user-facing message table
│   └── capi/tethernet_c.h     Only extern "C" boundary in the project
├── src/                       Module implementations and version.cc.in
├── tests/                     doctest unit test executable tethernet_tests
└── third_party/doctest/       Vendored doctest header
```

Module dependencies flow strictly downward with no cycles:

```mermaid
flowchart TB
    GUI["gui/ SwiftPM app and helper"] --> Lib["libtethernet.dylib"]
    Lib --> CAPI["tn_capi, extern C boundary"]
    CAPI --> Core["tn_core, bridge and Runtime"]
    CLI["tethernet-cli, target tethernet"] --> Core
    CLI --> Ver["tn_version"]
    CAPI --> Ver
    Core --> USB["tn_usb"]
    Core --> Net["tn_net"]
    Core --> RNDIS["tn_rndis"]
    Core --> Common["tn_common"]
    USB --> RNDIS
    USB --> Common
    Net --> Common
    RNDIS --> Common
```

`libtethernet.dylib` hides all C++ and statically linked `libusb` symbols via `cmake/tethernet_exports.txt` and exports only `_tn_*` so Swift imports only the C ABI.

## 4. Code and script conventions

C++ formatting follows `.clang-format`, and `.clang-tidy` enforces identifier casing:

| Item | Convention | Example |
| --- | --- | --- |
| Namespace | `lower_case` | `tethernet::rndis` |
| Types | `CamelCase` | `StateMachine`, `BpfLink` |
| Functions and methods | `CamelCase` | `SendMessage()`, `MaxFrameBytes()` |
| Local variables and parameters | `lower_case` | `frame_length`, `max_transfer_size` |
| Private and protected fields | `lower_case_` | `handle_`, `next_request_id_` |
| Constants and enumerators | `k` + `CamelCase` | `kMaxEthernetFrameBytes`, `kCacheLineSize` |
| Macros | `UPPER_CASE` | `TETHERNET_CACHE_ALIGNED` |
| File names | `snake_case` with `.cc` and `.h` | `spsc_ring.h`, `bpf_link.cc` |

Error handling splits by execution path:

* Initialization and control paths return `std::expected<T, Error>` carrying OS, `libusb`, or RNDIS codes and context strings.
* Data hot paths never throw, never allocate, and never construct `Error`; they signal status through return counts and atomic counters.
* Project code does not call `throw`, while `-fno-exceptions` stays off because `doctest` requires exceptions.

Shell scripts in `gui/Scripts/` must wrap variable expansions in braces such as `${VAR}` before non-ASCII punctuation so bash does not absorb UTF-8 lead bytes into variable names under `set -u`.

## 5. Localization and CI workflows

### 5.1 User-facing strings and localization

Keep user-facing text in centralized tables instead of inline string literals:

| Layer | Definition file | Formatted lookup | Unallocated lookup | Completeness check |
| --- | --- | --- | --- | --- |
| C++ library and CLI | [messages.def](include/tethernet/common/messages.def) | `Tr(Msg::kFoo, ...)` | `Text(Msg::kFoo)` | Table size `static_assert` and `common.i18n` |
| Swift GUI and helper | [LocalizedStrings.swift](gui/Sources/TethernetIPC/LocalizedStrings.swift) and [Localization.swift](gui/Sources/TethernetIPC/Localization.swift) | `L(.foo, ...)` | `L10n.text(.foo)` | Exhaustive switch and `LocalizationTests` |

Follow three rules across both tables:

1. Never call `Tr()` or `L()` on data hot paths because both allocate and format; use `Text(Msg::kFoo)` when static text is needed.
2. Keep placeholder count, order, and types synchronized across entries using `{0}` and `{1}` in C++ or `%1$@` and `%2$ld` in Swift.
3. Format Swift integer arguments with `%ld` and cast integers to `Int` at call sites so 64-bit values never truncate under `%d`.

Only English ships today. `Language`, `TextIn()`, `ParseLanguage()`, `tn_set_language`, XPC `setLanguage`, and `L10n.apply` stay wired to support adding another language via the checklists in [messages.def](include/tethernet/common/messages.def) and [LocalizedStrings.swift](gui/Sources/TethernetIPC/LocalizedStrings.swift). Change GUI language only through `AppModel.applyLanguage` so the app, `libtethernet`, and root helper stay synchronized.

### 5.2 CI workflows and releases

* `.github/workflows/tests.yml`, `.github/workflows/lint.yml`, and `.github/workflows/codeql.yml` scope macOS jobs via `.github/scripts/ci-scope.py` in an `ubuntu-latest` `scope` job on `pull_request`, skip irrelevant pushes to `main` via `push.paths` / `push.paths-ignore`, and report required status checks through lightweight `ubuntu-latest` gate jobs (`Tests Gate`, `Lint Gate`, `CodeQL Gate`) so docs-only or subsystem-scoped PRs never deadlock `Protect main` or waste macOS runners.
* `.github/workflows/tests.yml` runs on pushes to `main` (excluding docs/lint/release-only paths), pull requests, manual dispatch, and Mondays at 06:00 UTC. `schedule` and `workflow_dispatch` run all jobs unconditionally. `build-test`, `gui`, and `abi-check` run on `macos-15`, `macos-26`, and `xcode-27`; `deployment-target` for the macOS `13.3` compile floor, `tsan`, and `asan-ubsan` run only on `macos-26`. The `xcode-27` legs pin `/Applications/Xcode_27.1.app` to avoid selecting the `Xcode_27.2.0` release candidate symlink.
* `.github/workflows/lint.yml` runs `clang-format-diff.py` on changed C++ lines as a hard gate and runs `clang-tidy` as advisory output when C++, CMake, or lint config files change.
* `.github/workflows/codeql.yml` builds `arm64` C++ objects with `-DTETHERNET_BUILD_TESTS=OFF` so vendored `doctest` stays out of analysis, running on C++/CMake changes and Mondays at 06:30 UTC.
* `.github/workflows/build.yml` runs manual dispatch builds across `macos-26`, `macos-15`, and `xcode-27`; `.github/workflows/bench.yml` runs `tethernet_bench` in `Release` manually on `macos-26`.
* `.github/workflows/release.yml` builds stable `v*` tags excluding `v*-*` and invokes `update-tap.yml` using short-lived `mpv-builder-bot` installation tokens from `.github/actions/homebrew-tap-token`; `.github/workflows/pre-release.yml` publishes `v*-*` tags without touching the Homebrew tap.
* Every external GitHub Action is pinned to a 40-character commit SHA with a trailing version comment. Weekly Dependabot PRs in `.github/dependabot.yml` provide the upgrade review channel because SHA-pinned actions do not emit Dependabot alerts; use merge commits rather than squash or rebase on Dependabot PRs so `GITHUB_TOKEN` keeps CodeQL SARIF write access.

## 6. Build, test, and lint commands

```bash
# Configure and build C++ CLI, shared library, and offline unit tests
cmake -S . -B build -DTETHERNET_WARNINGS_AS_ERRORS=ON && cmake --build build -j"$(sysctl -n hw.ncpu)"
ctest --test-dir build --output-on-failure

# Validate lock-free queues under ThreadSanitizer
cmake -S . -B build-tsan -DTETHERNET_ENABLE_TSAN=ON && cmake --build build-tsan -j"$(sysctl -n hw.ncpu)"
ctest --test-dir build-tsan --output-on-failure

# Validate memory safety, UB, and optional root feth/BPF paths
cmake -S . -B build-asan -DTETHERNET_ENABLE_ASAN=ON -DTETHERNET_ENABLE_UBSAN=ON && cmake --build build-asan -j"$(sysctl -n hw.ncpu)"
UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 ctest --test-dir build-asan --output-on-failure
sudo env TETHERNET_ROOT_TESTS=1 ctest --test-dir build -V -R 'net\.'

# Build, test, and package the GUI bundle
TETHERNET_LIB_DIR="$PWD/build/lib" swift build --package-path gui
TETHERNET_LIB_DIR="$PWD/build/lib" swift test --package-path gui
cmake --build build --target gui && codesign --verify --deep --strict dist/Tethernet.app

# Build and run microbenchmarks without sanitizers
cmake -S . -B build-rel -DCMAKE_BUILD_TYPE=Release && cmake --build build-rel --target tethernet_bench -j"$(sysctl -n hw.ncpu)"
./build-rel/bin/tethernet_bench

# Check C++ diff formatting, Markdown lint, and CLI i18n smoke behavior
git diff -U0 --no-color origin/main -- '*.cc' '*.h' ':!:third_party/*' | python3 .github/scripts/clang-format-diff.py -p1 -style file
markdownlint-cli2 README.md CONTRIBUTORS.md AGENTS.md docs/*.md
./build/bin/tethernet-cli --lang en --list
ctest --test-dir build -R common.i18n --output-on-failure
```

## 7. Known pitfalls and mitigations

1. **Cache lines on Apple Silicon are 128 bytes.** Aligning SPSC queue indices to 64 bytes still leaves producer and consumer on the same cache line. Keep `kCacheLineSize = 128` everywhere.
2. **Minimum deployment target for `std::format`.** Floating-point `std::format` requires macOS 13.3 availability for `libc++` `std::to_chars`, enforced by `TETHERNET_MIN_MACOS_VERSION` in `CMakeLists.txt`.
3. **Avoid `std::hardware_destructive_interference_size`.** Apple `libc++` defines it as 256 bytes with constructive interference size at 64 bytes and triggers ABI warnings. Use `kCacheLineSize = 128` from [cache.h](include/tethernet/common/cache.h).
4. **BPF lacks zero-copy on Darwin, while batched writes exist on macOS 14 and newer.** Do not look for `BIOCSETZBUF`; use classic BPF with `BIOCIMMEDIATE=1`. `BIOCSBATCHWRITE` sends multiple frames per `write()` on macOS 14 and newer, and `BpfLink::WriteFramesBatched` falls back to single-frame writes on macOS 13.
5. **Call `BIOCSBLEN` before `BIOCSETIF`.** Calling `BIOCSBLEN` after attaching silently ignores the requested buffer size.
6. **Advance BPF read buffers using `bh_hdrlen`.** Never advance by `sizeof(struct bpf_hdr)` because alignment padding follows the header.
7. **Darwin `libusb` has no `detach_kernel_driver`.** If a kext claims an interface with `LIBUSB_ERROR_ACCESS`, only unloading that kext or installing a codeless driver match resolves it.
8. **Never require hardware or root in default unit tests.** Offline mock tests cover protocol and bridge logic; root `net.feth` tests skip cleanly when `TETHERNET_ROOT_TESTS` is unset.
9. **Never quote `--test-suite` arguments in `tests/CMakeLists.txt`.** Quotes pass through into `doctest`, which matches zero tests and exits with status 0 while masking real failures. Keep `--test-suite=${_suite}` unquoted.
10. **Use `FAIL_REGULAR_EXPRESSION` rather than `PASS_REGULAR_EXPRESSION` in CTest.** `PASS_REGULAR_EXPRESSION` overrides exit-code checks and would let assertion failures pass if zero-assertion guards triggered by accident; `FAIL_REGULAR_EXPRESSION` stays additive.
11. **Do not rely on `PeriodicTimer`'s default clock read in deterministic code.** `PeriodicTimer` defaults `start` to `MonotonicNanos()`, reading `clock_gettime_nsec_np(CLOCK_UPTIME_RAW)` slightly later than a caller's timestamp and creating deadline races. Pass `start` explicitly in tests and callers that share a clock base.
12. **Synchronous `libusb` interrupt transfers block forever on macOS.** `USBI_TRANSFER_OS_HANDLES_TIMEOUT` makes `libusb_get_next_timeout` skip transfers so `poll()` waits indefinitely, and `submit_interrupt_transfer` calls IOKit `ReadPipeAsync` instead of `ReadPipeAsyncTO` so timeouts are never honored even at 1 ms. Keep `UsbControlChannel::StartNotificationListener` asynchronous and check atomic flags inside `WaitForNotification`.
13. **`timeout = 0` means infinite wait in Darwin `libusb`.** Use `kProbeOnlyTimeoutMillis` for short control probes, and never expect timeout parameters to rescue synchronous interrupt reads.
14. **`BIOCSHDRCMPLT = 1` is mandatory on `feth` before `BIOCSETIF`.** Omitting it causes `bpfwrite` to fail immediately with `ENXIO` because `if_fake` rejects the `AF_UNSPEC` header-rebuild path; `BIOCSBATCHWRITE` also requires `BIOCSHDRCMPLT = 1`.
15. **`osascript ... with administrator privileges` drops `SIGTERM`.** Elevated child processes spawned through AppleScript never receive `SIGTERM` even when `kill` succeeds and signal masks are clear, causing false hang reports ending in `SIGKILL`. Test interactive signal teardown from a terminal with `sudo ./build/bin/tethernet-cli`.
16. **Verify quantitative slot budgets in queue and backpressure comments.** One 256-frame TX batch can need roughly 26 transfer slots against a 4-slot bulk OUT pool, while slots clear in hundreds of microseconds and the 4 MiB BPF buffer absorbs bursts. Check actual slot arithmetic before accepting comments that claim immediate frame drops on pool exhaustion are intentional instead of waiting on `WaitForSendCapacity`.
17. **Never let transient empty strings overwrite valid best-effort metadata.** While connecting, USB string descriptor reads can return empty strings across the brief occupancy race; `tn_list_devices` caches strings via `ReconcileDeviceStrings` keyed by bus, address, VID, and PID and clears entries on unplug. Helper occupancy tracks active session ownership via `sessionStarting` plus running or transitional `runState` rather than pointer non-nullness.
18. **SwiftUI does not track global string table lookups.** Increment `AppModel.languageRevision` on language switches, attach `.id(model.languageRevision)` to `MainWindowRoot` and `MenuBarPanel`, wrap menu bar `.commands` items in `AppMenuItems` and `FileMenuItems` views that read `languageRevision`, and make static localized string properties computed rather than `static let`.
19. **macOS 26 gates native window chrome on `LC_BUILD_VERSION` `sdk >= 26`.** SwiftPM links against the `14.0` deployment target SDK by default and renders legacy traffic lights on macOS 26 unless `gui/Package.swift` passes `-platform_version macos 14.0.0 26.5.0` when linking `TethernetApp`. Keep minimum OS at `14.0` and verify `sdk` with `otool -l` in `build-gui.sh`.
20. **Present the main window deterministically via `MainWindowManager`.** AppKit window creation in `applicationDidFinishLaunching` avoids SwiftUI `Window` scene delays during unactivated dev launches while keeping the `.prohibited` to `.regular` activation policy upgrade in `TethernetApplication.init()`.
21. **SwiftPM deployment-target linking affects Homebrew source builds too.** Any build omitting `-platform_version` gets legacy macOS window chrome.
22. **Button activation transactions animate SwiftUI transitions on macOS 26.** Suppress sidebar scale transitions by using `InstantButtonStyle`, a `PrimitiveButtonStyle` with `.transaction { $0.animation = nil }` plus `TapGesture` calling `trigger()`, and defer state writes to `DispatchQueue.main.async` inside `ButtonTurn.write` like `LogCard` filter controls.
23. **Set `hosting.sizingOptions = []` before attaching `MainWindowManager`'s `contentView`.** Default sizing pushes per-page SwiftUI height differences into window-frame animations on macOS 26, and a post-show +32 pt chrome settle resets `minSize` and `maxSize`. Re-pin `minSize` and `maxSize` idempotently in `windowDidBecomeMain` and `windowDidResize`; do not call `setFrame` on the settle event or macOS loops until `SIGTRAP`.
24. **Route VoiceOver `AXPress` synchronously and preserve Full Keyboard Access semantics.**
    * Call `ButtonTurn.writeDirect` synchronously from `.accessibilityAction(.default)` because macOS 26.5 drops `DispatchQueue.main.async` blocks inside out-of-process accessibility turns while `NSApp.currentEvent` can remain stale. Defer keyboard-driven updates in `ButtonTurn.write` so re-rendered key events do not double-step.
    * Read `keyboardAccess Enabled` from `com.apple.universalaccess` via `SelfAccessibility.isFullKeyboardAccessOn` rather than `NSApp.isFullKeyboardAccessEnabled` or `AppleKeyboardUIMode`.
    * In `SidebarMainWindow.performKeyEquivalent`, exclude `[.capsLock, .shift, .control, .option, .command]` explicitly because arrow `keyDown` events always carry `.function`. Claim bare arrows when `!isFirstResponderEditableText`, and handle Return alongside row `.onKeyPress(.return)`.
    * Keep sidebar rows `.focusable(SelfAccessibility.isFullKeyboardAccessOn || isSelected)` with no container `.focusable()`, use `.menu` rather than `.segmented` for keyboard-operable pickers, and do not re-introduce self-driven focus rings such as `sidebarRingRow`, `@FocusState` focus mirroring, or external `AXUIElementSetAttributeValue` calls.
25. **Required status checks on `main` enforce a PR-only workflow.** `strict_required_status_checks_policy` stays off so PR branches do not need constant rebases against `main`. Keep `Protect main` pointing at the stable gate checks (`Tests Gate`, `Lint Gate`, `CodeQL Gate`) rather than individual matrix leg names or raw `paths-ignore` workflow filters; skipping a matrix job or skipping a workflow entirely would otherwise leave required checks in `Expected` and block merges.
26. **Tap repository rulesets stop direct pushes, not the minted installation token.** `update-tap.yml` mints short-lived `mpv-builder-bot` installation tokens scoped to `justsrc/homebrew-tap` with `contents:write` and `pull_requests:write`. Only the tap repository's branch ruleset rejects direct pushes with `GH013`, and `contents:write` still reaches tap tags and releases not covered by branch rules.
