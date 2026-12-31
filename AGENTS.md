# AGENTS.md

Shared working memory for contributors and agents working on Tethernet. Update the relevant section when hardware measurements, build constraints, or implementation invariants change, and keep existing pitfall numbers in Section 7 fixed because source comments cite them by number.

## 1. Project summary

Tethernet is a userspace RNDIS driver for macOS. On the USB side it communicates with RNDIS devices such as Android phones in USB tethering mode through `libusb`, and on the network side it creates a `feth` virtual Ethernet pair and attaches BPF to read and write raw Ethernet frames.

## 2. Measured environment facts

Contributors recorded the hardware measurements below on macOS 26.5.1, Darwin 25.5.0, Apple Silicon `arm64`, with Apple clang 21.0.0. Cite these measurements rather than re-running exploratory probes unless the target OS or toolchain changes.

### 2.1 Toolchain

| Fact | Conclusion | How verified |
| --- | --- | --- |
| Apple clang 21 C++23 | `std::expected`, `std::byteswap`, `std::format`, `jthread`, `stop_token`, `latch`, and `counting_semaphore` all compile and run | Compiled and run on hardware |
| `std::expected` and `std::byteswap` under `-std=c++20` | Both belong to the C++23 standard library and fail to compile under C++20, so `CMakeLists.txt` requires C++23 | Compile test on hardware |
| `std::format` floating-point formatting | Depends on `libc++` `std::to_chars` availability annotations, so `TETHERNET_MIN_MACOS_VERSION` enforces a deployment floor of macOS 13.3 | `-mmacosx-version-min=13.0` build failure |
| `std::hardware_destructive_interference_size` | Defined in Apple `libc++` `<new>` as 256 bytes with constructive at 64 bytes, neither matching Apple Silicon, so `cache.h` hardcodes `kCacheLineSize = 128` | Source check in `cache.h` |
| Cache line size | `hw.cachelinesize` is 128 bytes, not 64, so SPSC queue padding aligns to 128 bytes | `sysctl hw.cachelinesize` |
| L1 data cache | 65,536 bytes | `sysctl hw.l1dcachesize` |
| CPU topology | 10 logical cores, 4 of them performance cores in `hw.perflevel0.logicalcpu`, so data-path threads request high QoS | `sysctl hw.ncpu hw.perflevel0.logicalcpu` |
| `-mcpu=native` | Works on Apple Silicon, left `OFF` by default in `cmake/Optimizations.cmake` so builds remain portable across M-series generations | Compile test on hardware |
| `ninja` | Not installed by default on the measurement machine, so CMake uses Unix Makefiles | `which ninja` |
| CMake | Version 4.3.3 on measurement host, minimum 3.24 in `CMakeLists.txt` | `cmake --version` |

### 2.2 libusb

| Fact | Conclusion |
| --- | --- |
| Version | `1.0.30.12037` under `/opt/homebrew/opt/libusb` |
| Header lookup | `pkg-config` locates the non-standard `include/libusb-1.0` path, with Homebrew and `/usr/local` fallbacks in `cmake/FindLibUSB.cmake` |
| Hotplug capability | `libusb_has_capability(LIBUSB_CAP_HAS_HOTPLUG)` returns `1` |
| Darwin link frameworks | Linking `LibUSB::LibUSB` requires `IOKit`, `CoreFoundation`, and `Security` |
| Offline test assumption | Automated unit tests must run against in-memory mock channels by default without assuming an attached RNDIS USB device |

### 2.3 Darwin BPF

| Fact | Conclusion |
| --- | --- |
| Zero-copy BPF | Absent on Darwin because SDK `net/bpf.h` lacks `BIOCSETZBUF`, `BIOCGETZMAX`, and `BIOCROTZBUF`; classic BPF with large `BIOCSBLEN` and batched `read()` is the fastest available path |
| Public ioctls in SDK `net/bpf.h` | `BIOCGBLEN`, `BIOCSBLEN`, `BIOCSETF`, `BIOCFLUSH`, `BIOCPROMISC`, `BIOCGDLT`, `BIOCGETIF`, `BIOCSETIF`, `BIOCSRTIMEOUT`, `BIOCGRTIMEOUT`, `BIOCGSTATS`, `BIOCIMMEDIATE`, `BIOCVERSION`, `BIOCGRSIG`, `BIOCSRSIG`, `BIOCGHDRCMPLT`, `BIOCSHDRCMPLT`, `BIOCGSEESENT`, `BIOCSSEESENT`, `BIOCSDLT`, `BIOCGDLTLIST`, and `BIOCSETFNR` |
| `struct bpf_hdr` traversal | Iterate packets using `bh_hdrlen` rather than `sizeof(bpf_hdr)` and align offsets with `BPF_WORDALIGN` where `BPF_ALIGNMENT` equals 4 bytes |
| Batch write private ioctl | `BIOCSBATCHWRITE`, value `0x8004428f`, works on macOS 14 and newer with consecutive aligned `bpf_hdr` plus frame records and `BIOCSHDRCMPLT=1`; runtime fallback sends single frames when the ioctl fails on older releases |
| Additional private ioctls | `BIOCSNOTSTAMP` at `0x80044291`, `BIOCSWRITEMAX` at `0x8004428c`, `BIOCSDIRECTION` at `0x8004428a`, and `BIOCSHEADDROP` at `0x80044280`, declared manually because macOS 26 moved them to an unshipped `net/bpf_private.h` header |
| `BIOCSBLEN` cap | `debug.bpf_bufsize_cap` is `33554432` bytes; larger requests clamp silently and write the effective size back via `_IOWR`, so callers must allocate `read()` buffers using the returned length to avoid `EINVAL` |
| `BIOCSHDRCMPLT` | Must be set to `1` so `bpfwrite` takes the raw `DLIL_OUTPUT_FLAGS_RAW` path without stripping or rebuilding the 14-byte header, and as a prerequisite for `BIOCSBATCHWRITE` |
| Single-frame write length cap | `BPF_WRITE_LEEWAY` is `18`; with `BIOCSHDRCMPLT=1`, each written frame must stay within interface MTU plus 18 bytes |
| `BIOCSRTIMEOUT` resolution | Kernel tick resolution is 10 ms on `kern.clockrate` `hz=100`, and passing `{0, 0}` blocks forever |
| Read model | Use `BIOCIMMEDIATE=1` with a dedicated blocking `read()` thread instead of `kqueue` to save one `kevent()` syscall per batch |
| Cloning `/dev/bpf*` | Darwin has no `/dev/bpf` clone node, so probe `/dev/bpf0` upward up to `debug.bpf_maxdevices` at `256`, advance on `EBUSY`, and stop on `ENOENT` |
| Device permissions | macOS has no `access_bpf` group; `/dev/bpf*` nodes are mode `0600` owned by `root:wheel` |

### 2.4 Darwin feth

| Fact | Conclusion |
| --- | --- |
| Driver presence | Built in under the `net.link.fake.*` sysctl tree |
| Default sysctl values measured | `max_mtu = 2048`, `tx_headroom = 32`, `buflet_size = 512`, `qset_cnt = 4`, and `link_layer_aggregation_factor = 96` |
| Creation privilege | Requires root; unprivileged `SIOCIFCREATE2` fails with `Operation not permitted` |
| `struct ifdrv` ABI | Absent from public `net/if.h`; declared in `include/tethernet/net/darwin_abi.h` with `#pragma pack(4)` and `sizeof == 40` verified by `static_assert` so `SIOCSDRVSPEC` at `0x8028697b` and `SIOCGDRVSPEC` at `0xc028697b` encode cleanly |
| `struct if_fake_request` ABI | Absent from public SDK; 32 zero-filled reserved bytes followed by a 128-byte union totaling 160 bytes, unchanged from `xnu-7195` through `xnu-12377`, with `IF_FAKE_S_CMD_SET_PEER = 1` and `IF_FAKE_G_CMD_GET_PEER = 1` |
| `SET_PEER` kernel checks | Kernel returns `EINVAL` unless `ifd_len >= 160`, all 32 bytes of `reserved` equal zero, both interfaces are `feth` Ethernet devices, neither already has a peer, and the caller is root |
| Pair data flow | Frames sent by the host on `feth0` arrive as input on `feth1`, and frames written via BPF to `feth1` enter `feth0` as host input without looping back to `feth1`, so one BPF descriptor on `feth1` handles both directions |
| Loopback suppression | Setting `BIOCSSEESENT=0` sets direction to `BPF_D_IN` and filters out frames written to `feth1` |
| Interface flags | Both `feth0` and `feth1` must carry `IFF_UP`; `bpfwrite` returns `ENETDOWN` when down |
| Sysctl snapshot behavior | Kernel snapshots `hwcsum`, `fcs`, `tso_support`, `lro`, `trailer_length`, `separate_frame_header`, and `max_mtu` into the `feth` instance during `feth_clone_create()`, so `VerifyFethSysctls()` rejects non-zero offload flags before creation |
| Kernel-assigned MAC and strategy | Kernel assigns locally administered `'f','e','t','h'` prefixes; Tethernet sets `feth0` to `OID_802_3_PERMANENT_ADDRESS` before bringing interfaces up while leaving `feth1` distinct to prevent IPv6 link-local DAD collisions |
| Promiscuous mode | `BIOCPROMISC` is unnecessary on `feth` because `feth_output_common` delivers frames to taps unconditionally |
| DHCP and configuration | Run `ipconfig set feth0 DHCP` and tear down with `ipconfig set feth0 NONE`; `networksetup` rejects `feth` because it has no IOKit node in `SCNetworkInterface` |
| `feth` mbuf ceiling | Community reports note kernel mbuf overflow and panic above roughly 5 to 8 Gbps; USB RNDIS traffic stays well below that range |
| Public ioctls in `sys/sockio.h` | `SIOCSIFFLAGS`, `SIOCGIFFLAGS`, `SIOCSIFMTU`, `SIOCSIFLLADDR`, `SIOCIFCREATE`, `SIOCIFDESTROY`, `SIOCIFCREATE2`, `SIOCSDRVSPEC`, and `SIOCGDRVSPEC` |
| Interface name cap | `IFNAMSIZ` is 16 bytes |

### 2.5 Development and CI constraints

* Unprivileged runs cannot create `feth` pairs or open `/dev/bpf*`, so root network tests skip unless `TETHERNET_ROOT_TESTS=1` is set as root.
* USB control and bridge logic abstract behind mock channels so `tethernet_tests` and `tethernet_bench` run with no physical device connected.

## 3. Repository layout

```text
Tethernet/
├── .clang-format              Google-based C++ formatting, 100 columns
├── .clang-tidy                Static analysis and identifier naming rules
├── .github/
│   ├── actions/               Composite action minting short-lived tap tokens
│   ├── scripts/               Vendored clang-format-diff.py for lint gates
│   ├── workflows/             tests, build, lint, codeql, bench, release, pre-release, update-tap
│   └── dependabot.yml         Weekly action updates and merge rules
├── .markdownlint.jsonc        Markdownlint configuration
├── AGENTS.md                  Agent and contributor working memory
├── CMakeLists.txt             Top-level build definition, C++23, macOS 13.3 floor
├── CONTRIBUTORS.md            Contributor credits
├── LICENSE                    MIT license text
├── README.md                  Project overview and quick start
├── THIRD_PARTY_NOTICES.md     libusb LGPL-2.1 and doctest MIT notices
├── benchmarks/                In-tree microbenchmarks and tethernet_bench target
├── cmake/                     LibUSB discovery, warnings, sanitizers, optimization, symbol allowlist
├── docs/                      GUI, CLI, troubleshooting, build, design, and protocol docs
├── gui/
│   ├── Package.swift          SwiftPM targets and macOS 26 SDK linker version flag
│   ├── Resources/             Info.plist, AppIcon.icns, LaunchDaemon plist
│   ├── Scripts/               build-gui.sh, install-helper.sh, uninstall-helper.sh
│   ├── Sources/CTethernet/    Module map with symlinked C ABI headers
│   ├── Sources/TethernetIPC/  Shared XPC protocol, localization table, auth helpers
│   ├── Sources/TethernetUIModel/  Testable sidebar state and button turn routing
│   ├── Sources/TethernetCore/ Swift wrapper around libtethernet
│   ├── Sources/TethernetHelper/  Root LaunchDaemon helper
│   ├── Sources/TethernetApp/  SwiftUI app shell and views
│   └── Tests/                 TethernetIPCTests and TethernetUIModelTests
├── include/tethernet/         Public C++ headers and C ABI declarations
│   ├── common/messages.def    X-macro user-facing message table
│   └── capi/tethernet_c.h     Only extern "C" boundary in the project
├── src/                       Module implementations and version.cc.in
├── tests/                     doctest unit test executable tethernet_tests
└── third_party/doctest/       Vendored doctest 2.4.12 header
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

Swift cannot import C++ interfaces that use `std::expected`, `std::span`, or abstract base classes, so `libtethernet` hides all C++ symbols and exports only `_tn_*` via `cmake/tethernet_exports.txt`.

## 4. Code conventions

Identifier style matches `.clang-tidy`:

| Item | Convention | Example |
| --- | --- | --- |
| Namespace | `lower_case` | `tethernet::rndis` |
| Types | `CamelCase` | `RndisStateMachine`, `BpfLink` |
| Functions and methods | `CamelCase` | `SendEncapsulatedCommand()` |
| Local variables and parameters | `lower_case` | `frame_len`, `max_transfer_size` |
| Private and protected fields | `lower_case_` | `handle_`, `request_id_` |
| Constants and enumerators | `k` + `CamelCase` | `kMaxFrameSize`, `kCacheLineSize` |
| Macros | `UPPER_CASE` | `TETHERNET_CACHE_ALIGNED` |
| File names | `snake_case` with `.cc` and `.h` | `spsc_ring.h`, `bpf_link.cc` |

Error handling splits by path:

* Initialization and control paths return `std::expected<T, Error>` carrying OS, `libusb`, or RNDIS codes and context strings.
* Data hot paths never throw, never allocate, and never return `std::expected`; they signal status through return counts and atomic counters.
* Project code does not use `throw`, while global `-fno-exceptions` stays off because `doctest` requires exceptions.

## 5. Language plumbing, CI, and current state

### 5.1 User-facing strings and language rules

Keep user-facing strings in message tables rather than inline literals:

| Layer | Message table | Formatted lookup | Unallocated lookup | Completeness check |
| --- | --- | --- | --- | --- |
| C++ library and CLI | `include/tethernet/common/messages.def` | `Tr(Msg::kFoo, ...)` | `Text(Msg::kFoo)` | Table size assertion and `common.i18n` |
| Swift GUI and helper | `gui/Sources/TethernetIPC/LocalizedStrings.swift` | `L(.foo, ...)` | `L10n.text(.foo)` | Exhaustive Swift switch and `LocalizationTests` |

Enforce three rules across both tables:

1. Never call `Tr()` or `L()` on the data hot path because both allocate and format; use `Text(Msg::kFoo)` when the hot path needs static text.
2. Keep placeholder count, order, and types synchronized across entries; reorder in C++ with `{0}` and `{1}` and in Swift with `%1$@` and `%2$ld`.
3. Format Swift integer arguments with `%ld` and cast integers to `Int` at call sites so 64-bit values never truncate under `%d`.

Only English is currently shipped, while multi-language plumbing remains intact for `Language`, `TextIn()`, `ParseLanguage()`, `tn_set_language`, XPC `setLanguage`, and `L10n.apply` so adding another language stays a five-step change documented at the top of `include/tethernet/common/messages.def`. Always update language state through `AppModel.applyLanguage` so the app UI, `libtethernet`, and the root LaunchDaemon helper stay in sync.

### 5.2 CI workflows

* `tests.yml` runs on pushes to `main`, pull requests, manual dispatch, and a Monday cron schedule. Matrices cover `macos-15`, `macos-26`, and `xcode-27` for C++, GUI, ABI root checks, TSan, ASan plus UBSan, and a macOS 13.3 minimum compile check.
* `lint.yml` enforces `clang-format` on changed diff lines via `.github/scripts/clang-format-diff.py` and runs `clang-tidy` as advisory output.
* `codeql.yml` builds with `-DTETHERNET_BUILD_TESTS=OFF` and `-DCMAKE_OSX_ARCHITECTURES=arm64` so CodeQL tracing on macOS compiles arm64 objects matching Homebrew `libusb` while skipping vendored `doctest`.
* `release.yml` handles `v*` excluding `v*-*` and invokes `update-tap.yml` using short-lived `mpv-builder-bot` GitHub App tokens from `.github/actions/homebrew-tap-token`; `pre-release.yml` handles `v*-*` tags without updating the Homebrew tap.
* Workflows pin every external action to a 40-character commit SHA with a trailing version comment. Because Dependabot does not emit security alerts for SHA-pinned actions, weekly Dependabot PRs provide the upgrade review boundary.

### 5.3 Current verification baseline

* `tests/CMakeLists.txt` registers 23 CTest entries covering 22 named suites plus `all`.
* `gui/Package.swift` test targets register 30 unit tests across `TethernetIPCTests` with 17 tests and `TethernetUIModelTests` with 13 tests.
* Hardware bring-up confirmed USB enumeration, interface claims, RNDIS handshakes, `feth` private ABI pairing, `BIOCSBATCHWRITE`, `BIOCSNOTSTAMP`, and root ARP round-trip injection.
* Before modifying GUI, XPC, C ABI, or `Runtime` threading code, read [docs/GUI-ARCHITECTURE.md](docs/GUI-ARCHITECTURE.md) and [docs/GUI-SPIKE.md](docs/GUI-SPIKE.md) to preserve `tn_session` teardown ordering, Mach-O re-signing, `cp -a` symlink packaging, authorization re-checking, and macOS 26 window and sidebar invariants.

## 6. Hardware verification

### 6.1 Verified USB behavior

1. Non-root macOS processes can open RNDIS USB devices with `libusb_open`, claim interfaces, and exchange transfers. Only `feth` creation and `/dev/bpf*` access require root, so `tethernet-cli --list` stays unprivileged.
2. `libusb_kernel_driver_active()` returning `1` on macOS only indicates an IOKit match, not exclusive ownership. On Android composite devices, `AppleUserECMData` matches `0a/00/00` with `kernel_driver_active == 1` yet `libusb_claim_interface` still succeeds, while kernel extensions on CDC-ACM `02/02/01` or HID `03/00/00` fail with `LIBUSB_ERROR_ACCESS`. Never reject an interface from `kernel_driver_active()` alone; attempt `libusb_claim_interface()` directly. Communication interfaces on `02/02/ff` match no built-in macOS driver.

### 6.2 Verified feth and BPF behavior

1. `SIOCSDRVSPEC` pairing with `struct if_fake_request`, MTU and MAC configuration, and link up and down lifecycles succeed on macOS 26.
2. Both `BIOCSBATCHWRITE` and `BIOCSNOTSTAMP` succeed on macOS 26.
3. Measured in `BIOCSBLEN`, `BIOCSETIF`, `BIOCGBLEN` sequence, requests from 4 KiB through 32 MiB apply verbatim, while 64 MiB and 2 GiB clamp to 32 MiB or `0x2000000`. Do not infer the limit from `sysctl debug.bpf_maxbufsize`, which reports 512 KiB on the test host.
4. Writing an ARP request to driver-side `feth1` BPF delivers an ARP reply from the peer host IP stack on `feth0` back through the same `feth1` BPF descriptor without echoing the outgoing frame when `BIOCSSEESENT=0`.
5. Complete startup through `SIGTERM` and `SIGINT` cleans up both `feth` interfaces without modifying the system default route.

### 6.3 Remaining local verification items

* Run local throughput measurements on our own hardware using `tethernet_bench` and real-device `iperf3`.
* Confirm whether `IPMonitor` adopts custom DNS servers under static IP mode as reliably as DHCP.

### 6.4 Real-device Android quirks

* Android tethering commonly exposes wireless RNDIS at `e0/01/03` with multi-packet aggregation where `MaxPacketsPerMessage > 1`.
* Some Android devices randomize the RNDIS MAC on every session; never cache the device MAC as a persistent identifier.
* Android's `/proc/net/dev` `rx_errs` counter on `rndis0` can increment on valid traffic; diagnose TX loss using Tethernet's own counters rather than phone-side `rx_errs`.

### 6.5 Fixed TX frame drops under load

* **Root cause.** `Bridge::RunTransmitExtractor` called `AddDroppedFull()` and discarded the remaining batch whenever `SendFrames()` returned `0` on a full bulk OUT transfer pool, even though slots clear within hundreds of microseconds and the 4 MiB BPF buffer absorbs bursts.
* **Fix.** `SendFrames()` now returns `SendOutcome{consumed, sent_frames, sent_bytes, skipped}`. When `consumed == 0`, the transmit thread waits up to 50 ms on `WaitForSendCapacity()` signaled by USB OUT completions before rechecking shutdown or pause state. Oversized or short frame skips and transfer errors are now accounted accurately instead of inflating `sent` or disappearing.

## 7. Known pitfalls and mitigations

1. **Cache lines on Apple Silicon are 128 bytes.** Aligning SPSC queue indices to 64 bytes still leaves producer and consumer on the same cache line. Keep `kCacheLineSize = 128` everywhere.
2. **Minimum deployment target for `std::format`.** Floating-point `std::format` requires macOS 13.3 availability for `libc++` `std::to_chars`, enforced by `TETHERNET_MIN_MACOS_VERSION` in `CMakeLists.txt`.
3. **Avoid `std::hardware_destructive_interference_size`.** Apple `libc++` reports 256 bytes instead of 128 bytes and triggers ABI warnings; use `kCacheLineSize = 128` from `include/tethernet/common/cache.h`.
4. **BPF lacks zero-copy on Darwin.** Do not look for `BIOCSETZBUF`; rely on classic BPF with large buffers and batched writes where supported.
4b. **Batch BPF writes exist on macOS 14 and newer.** Earlier notes assumed Darwin lacked batch writes, which is false. `BIOCSBATCHWRITE` sends multiple frames per `write()` on macOS 14+ and `BpfLink::WriteFramesBatched` falls back cleanly on macOS 13.
5. **Call `BIOCSBLEN` before `BIOCSETIF`.** Calling `BIOCSBLEN` after attaching silently ignores the requested buffer size.
6. **Advance BPF read buffers using `bh_hdrlen`.** Never advance by `sizeof(struct bpf_hdr)` because alignment padding follows the header.
7. **Darwin `libusb` has no `detach_kernel_driver`.** If a kext claims an interface with `LIBUSB_ERROR_ACCESS`, only unloading that kext or installing a codeless driver match resolves it.
8. **Never require hardware or root in default unit tests.** Offline mock tests cover protocol and bridge logic; root `net.feth` tests skip cleanly when `TETHERNET_ROOT_TESTS` is unset.
9. **Never quote `--test-suite` arguments in `tests/CMakeLists.txt`.** Quotes pass through into `doctest`, which matches zero tests and exits with status 0 while masking real failures. Keep `--test-suite=${_suite}` unquoted.
10. **Use `FAIL_REGULAR_EXPRESSION` rather than `PASS_REGULAR_EXPRESSION` in CTest.** `PASS_REGULAR_EXPRESSION` overrides exit-code checks and would let assertion failures pass if zero-assertion guards triggered by accident; `FAIL_REGULAR_EXPRESSION` stays additive.
11. **Timers must not sample the clock in constructors.** `PeriodicTimer` originally called `clock()` during construction and introduced race flakes against caller timestamps; pass the start timestamp explicitly.
12. **Synchronous `libusb` interrupt transfers block forever on macOS.** Two Darwin backend behaviors cause this hang. `USBI_TRANSFER_OS_HANDLES_TIMEOUT` makes `libusb_get_next_timeout` skip transfers so `poll()` waits infinitely, and `submit_interrupt_transfer` calls IOKit `ReadPipeAsync` instead of `ReadPipeAsyncTO` so timeouts are never honored even at 1 ms. Keep `UsbControlChannel::StartNotificationListener` asynchronous and check atomic flags inside `WaitForNotification`.
13. **`timeout = 0` means infinite wait in Darwin `libusb`.** Use `kProbeOnlyTimeoutMillis` for short control probes, and never expect timeout parameters to rescue synchronous interrupt reads.
14. **`BIOCSHDRCMPLT = 1` is mandatory on `feth` before `BIOCSETIF`.** Omitting it causes `bpfwrite` to fail immediately with `ENXIO` because `if_fake` rejects the `AF_UNSPEC` header-rebuild path; `BIOCSBATCHWRITE` also requires `BIOCSHDRCMPLT = 1`.
15. **`osascript ... with administrator privileges` drops `SIGTERM`.** Elevated child processes spawned through AppleScript never receive `SIGTERM` even when `kill` succeeds and the signal masks are clear. This produces false hang reports ending in `SIGKILL`. Test interactive signal teardown from a terminal with `sudo ./build/bin/tethernet-cli`.
16. **Verify quantitative claims behind "deliberate" comments.** The old TX drop comment sounded plausible until checking the numbers showed one 256-frame batch could need roughly 26 transfer slots against a 4-slot pool. State numbers when writing design rationales.
17. **Never let transient empty strings overwrite valid best-effort metadata.** While connecting, USB string descriptor reads can return empty strings across the brief occupancy race; `tn_list_devices` caches strings via `ReconcileDeviceStrings` keyed by bus, address, VID, and PID and clears entries on unplug. Helper occupancy also tracks active session ownership via `sessionStarting` plus running or transitional `runState` rather than pointer non-nullness.
18. **SwiftUI does not track global string table lookups.** Increment `AppModel.languageRevision` on language switches, attach `.id(model.languageRevision)` to `MainWindowRoot` and `MenuBarPanel`, wrap menu bar `.commands` items in dedicated view structs that read `languageRevision`, and make all static localized string properties computed rather than `static let`.
19. **macOS 26 gates native window chrome on `LC_BUILD_VERSION` `sdk >= 26`.** SwiftPM links against the `14.0` deployment target SDK by default and renders legacy traffic lights on macOS 26 unless `gui/Package.swift` passes `-platform_version macos 14.0.0 26.5.0` when linking `TethernetApp`. Keep minimum OS at `14.0` and verify `sdk` with `otool -l` in `build-gui.sh`.
20. **Present the main window deterministically via `MainWindowManager`.** AppKit window creation in `applicationDidFinishLaunching` avoids SwiftUI `Window` scene delays during unactivated dev launches while keeping the `.prohibited` to `.regular` activation policy upgrade in `TethernetApplication.init()`.
21. **SwiftPM deployment-target linking affects Homebrew source builds too.** Any build omitting `-platform_version` gets legacy macOS window chrome.
22. **Button activation transactions animate SwiftUI transitions on macOS 26.** Suppress sidebar scale transitions by using `InstantButtonStyle`, a `PrimitiveButtonStyle` with `.transaction { $0.animation = nil }` plus `TapGesture` calling `trigger()`, and defer state writes to `DispatchQueue.main.async` inside `ButtonTurn.write` just like `LogCard` filter controls.
23. **Set `hosting.sizingOptions = []` before attaching `MainWindowManager`'s `contentView`.** Default sizing pushes per-page SwiftUI height differences into window-frame animations on macOS 26, and a post-show +32 pt chrome settle resets `minSize` and `maxSize`. Re-pin `minSize` and `maxSize` idempotently in `windowDidBecomeMain` and `windowDidResize`; do not call `setFrame` on the settle event or macOS loops until `SIGTRAP`.
24. **macOS 26.5 drops async blocks scheduled inside out-of-process accessibility turns, while `NSApp.currentEvent` can remain stale.** VoiceOver `AXPress` must invoke `ButtonTurn.writeDirect` synchronously from `.accessibilityAction(.default)`, whereas keyboard-driven `ButtonTurn.write` must defer to avoid double-stepping on re-rendered key events. Under real Full Keyboard Access, read `keyboardAccess Enabled` from `com.apple.universalaccess` via `SelfAccessibility.isFullKeyboardAccessOn` rather than `NSApp.isFullKeyboardAccessEnabled` or `AppleKeyboardUIMode`. In `SidebarMainWindow.performKeyEquivalent`, check modifier exclusions explicitly with `[.capsLock, .shift, .control, .option, .command]` because arrow `keyDown` events always carry `.function`. Keep rows `.focusable(SelfAccessibility.isFullKeyboardAccessOn || isSelected)` with no container `.focusable()`, claim bare arrow keys whenever `!isFirstResponderEditableText`, keep Return claiming plus row `.onKeyPress(.return)`, use `.menu` rather than `.segmented` for keyboard-operable pickers, and do not re-introduce self-driven focus rings such as `sidebarRingRow`, `@FocusState` focus mirroring, or external `AXUIElementSetAttributeValue` calls.
25. **Required status checks on `main` enforce a PR-only workflow.** `strict_required_status_checks_policy` stays off so PR branches do not need constant rebases against `main`, and required check names must stay synchronized with matrix job names in `tests.yml` whenever OS legs or build types change.
26. **Tap repository rulesets stop direct pushes, not the minted installation token.** `update-tap.yml` mints short-lived `mpv-builder-bot` installation tokens scoped to `justsrc/homebrew-tap` with `contents:write` and `pull_requests:write`. Only the tap repository's branch ruleset rejects direct pushes with `GH013`, and note that `contents:write` also reaches tap tags and releases not covered by branch rules.
27. **`commit.signoff` does not exist in git, and `web_commit_signoff_required` only checks web edits.** Git 2.56 only reads `format.signoff` for patches, so inspect `Signed-off-by:` trailers rather than git config values, and pass `-s` when a task requires CLI sign-off.
28. **Never embed credentials in git remote URLs.** Remote URLs expose tokens in `.git/config`, process argument lists, and failure tracebacks. Configure a local `credential.helper ""` reset paired with `credential.https://github.com.helper '!gh auth git-credential'` and supply `GH_TOKEN` per push invocation.
29. **Never leave blank lines inside a GitHub Flavored Markdown table.** A blank line terminates the table so subsequent pipe rows render as plain paragraphs.

## 8. Common commands

```bash
# Configure and build with warnings as errors
cmake -S . -B build -DTETHERNET_WARNINGS_AS_ERRORS=ON && cmake --build build -j10

# Run C++ unit tests
ctest --test-dir build --output-on-failure

# Verify lock-free queues under ThreadSanitizer
cmake -S . -B build-tsan -DTETHERNET_ENABLE_TSAN=ON && cmake --build build-tsan -j10 \
  && ctest --test-dir build-tsan --output-on-failure

# Build and run local microbenchmarks cleanly without sanitizers
cmake -S . -B build-rel -DCMAKE_BUILD_TYPE=Release && cmake --build build-rel -j10 \
  && ./build-rel/bin/tethernet_bench

# Build, test, and package the GUI
TETHERNET_LIB_DIR=$PWD/build/lib swift build --package-path gui
TETHERNET_LIB_DIR=$PWD/build/lib swift test --package-path gui
./gui/Scripts/build-gui.sh

# Spot-check CLI locale behavior after message changes
./build/bin/tethernet-cli --lang en --help
./build/bin/tethernet-cli --lang en --list
ctest --test-dir build -R common.i18n --output-on-failure
```
