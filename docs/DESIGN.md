# Tethernet design document

This document explains why Tethernet is structured the way it is. For wire-format offsets and constants, see [RNDIS-PROTOCOL.md](RNDIS-PROTOCOL.md). For verified environment facts and pitfalls, see [../AGENTS.md](../AGENTS.md).

## 1. Problem and approach

The macOS kernel ships no RNDIS driver. Every `IOKitPersonalities` entry across CDC-family kexts in `/System/Library/Extensions` misses RNDIS:

| Kext personality | Match condition |
| --- | --- |
| `AppleUSBACMControl0` | Class 2, subclass 2, protocol 0 |
| `AppleUSBACMControl1` | Class 2, subclass 2, protocol 1 |
| `AppleUSBECMControl` | Class 2, subclass 6 |
| `AppleUSBNCMControl` | Class 2, subclass 13 |
| `AppleUSBWCMControl` | Class 2, subclass 8 |

Standard RNDIS communication interfaces use `{0x02, 0x02, 0xFF}`, so neither protocol 0 nor protocol 1 matches. The `{0xE0, 0x01, 0x03}` wireless-class variant common on Android phones has no `0xE0` personality at all.

Four options exist on macOS:

| Approach | Pure user space | Requirement | Semantic level | Verdict |
| --- | --- | --- | --- | --- |
| Kernel extension | No | Apple kext signing entitlement or disabled SIP | L2 | Infeasible on Apple Silicon under Full Security |
| `NEPacketTunnelProvider` | Yes | Paid developer account, entitlement, app bundle | L3 | Requires implementing ARP, ND, and DHCP in user space |
| `utun` | Yes | Root | L3 | Same L3 protocol burden, plus Ethernet header stripping |
| `feth` plus BPF | Yes | Root | L2 | Chosen by Tethernet |

Tethernet uses `feth` and BPF because RNDIS carries raw L2 Ethernet frames. Passing raw Ethernet frames between USB and `feth` lets the device DHCP server and ARP broadcasts reach the macOS IP stack directly, so Tethernet needs no user-space ARP proxy, IPv6 neighbor discovery handler, or DHCP client.

Running in user space avoids kernel extensions such as [HoRNDIS](https://github.com/jwise/HoRNDIS). SIP stays enabled, Apple Silicon Macs keep Full Security, macOS upgrades break no kext approvals, and faults exit a process instead of causing a kernel panic.

Four trade-offs apply. Creating `feth` pairs and opening `/dev/bpf*` requires root privileges, one extra `mbuf` copy per direction caps peak throughput below raw USB link speed, and Darwin `bpfwrite` limits frames to `MTU + 18` bytes. You also start `Tethernet.app` or `tethernet-cli` to expose the interface, though `com.tethernet.helper` keeps an active connection running if you quit the GUI.

## 2. Overall architecture

```text
┌────────────────────────────── macOS kernel ───────────────────────────────┐
│                                                                           │
│   IP stack / routing / DHCP client                                        │
│        │                                                                  │
│        ▼                                                                  │
│   ┌─────────┐    if_fake peer pair    ┌─────────┐                         │
│   │  feth0  │ ◄─────────────────────► │  feth1  │                         │
│   │ system  │                         │ driver  │                         │
│   └─────────┘                         └────┬────┘                         │
│    IP + routes                             │ BPF, single descriptor       │
│    MAC = device permanent address          │ for both receive and send    │
└────────────────────────────────────────────┼──────────────────────────────┘
                                             │ read() / write() raw Ethernet frames
┌────────────────────────────────────────────┼──────────────────────────────┐
│   Tethernet user space                     ▼                              │
│                                                                           │
│   ┌────────── core::Bridge, 3 data-path threads ──────────────────────┐   │
│   │ TX: BPF batch read -> coalesce RNDIS_PACKET_MSG -> async bulk OUT │   │
│   │ RX: bulk IN callback -> split -> FrameRing -> batched BPF write   │   │
│   └────────────────────────────────┬──────────────────────────────────┘   │
│                                    │                                      │
│   ┌────────── rndis::StateMachine, Runtime control thread ────────────┐   │
│   │ INITIALIZE / QUERY / SET / KEEPALIVE / RESET / INDICATE_STATUS /  │   │
│   │ HALT                                                              │   │
│   └────────────────────┬──────────────────────────────────────────────┘   │
│                        │                                                  │
│   ┌────────────────────┴─── usb::Device and DataChannel (libusb) ─────┐   │
│   │ control:      SEND_ENCAPSULATED_COMMAND /                         │   │
│   │               GET_ENCAPSULATED_RESPONSE                           │   │
│   │ notification: interrupt IN (RESPONSE_AVAILABLE)                   │   │
│   │ data:         bulk IN / bulk OUT (async, pooled)                  │   │
│   └────────────────────────┬──────────────────────────────────────────┘   │
└────────────────────────────┼──────────────────────────────────────────────┘
                             │ USB
                      ┌──────┴───────┐
                      │ RNDIS device │
                      └──────────────┘
```

### Modules and dependency direction

Dependencies flow strictly in one direction without reverse edges or cycles:

```text
tn_common  <- errors, logging, byte order, lock-free queues, statistics, QoS
   ^
tn_rndis   <- common; wire format and state machine, pure logic with no I/O
tn_net     <- common; feth lifetime and BPF link
tn_usb     <- common, rndis; libusb wrapper
   ^
tn_core    <- all of the above; data-path bridge and runtime orchestration
   ^
tethernet-cli <- core; command-line executable
tn_capi       <- core; extern "C" boundary packaged into libtethernet.dylib
   ^
gui/          <- libtethernet.dylib; SwiftUI app and privileged LaunchDaemon
```

Keeping `tn_rndis` free of real I/O lets tests exercise the entire RNDIS encoder, decoder, and state machine offline without a USB device or root privileges. For that reason `ControlChannel` lives in `tn_rndis` and `tn_usb` implements it.

## 3. Data-flow semantics

Confirmed against the XNU `feth_output_common()` implementation:

| Event | On `feth0`, system side | On `feth1`, driver side |
| --- | --- | --- |
| Host IP stack sends a frame from `feth0` | Output tap | Input tap, delivered as input |
| Tethernet calls `write()` on `feth1` BPF | Delivered as input to IP stack | Output tap |

Two rules follow from this symmetry:

1. BPF only needs to attach to `feth1`. One descriptor handles both receiving host TX traffic and transmitting device RX traffic.
2. `BIOCSSEESENT` must be set to `0`, which configures `BPF_D_IN` capture direction. That filters out frames Tethernet itself wrote to `feth1` and prevents an immediate packet loop.

## 4. Concurrency model

Data movement uses three dedicated threads alongside the `libusb` IOKit runloop thread and `Runtime`'s control thread. Hot threads request `USER_INTERACTIVE` QoS so macOS schedules them on performance cores without oversubscribing them.

| Thread | Responsibility | Blocking point | QoS |
| --- | --- | --- | --- |
| `usb-event` | Runs `libusb_handle_events` and all transfer callbacks | Event pipe | `USER_INTERACTIVE` |
| `rx-inject` | Pulls batches from `FrameRing` and executes batched BPF writes | Short spin then yield when empty | `USER_INTERACTIVE` |
| `tx-extract` | Blocks on BPF `read()`, aggregates RNDIS packets, submits async bulk OUT | BPF `read()` | `USER_INTERACTIVE` |
| `rndis-ctl` | Owned by `Runtime`; runs startup, `Poll()`, keep-alive, and teardown | Condition variable wait | `USER_INITIATED` |

### Why receive splits across two threads

`libusb` transfer callbacks run while holding `ctx->event_waiters_lock`. Performing a blocking BPF `write()` syscall inside a callback stalls every thread waiting on synchronous `libusb` transfers, including `rndis-ctl`. Instead, the bulk IN callback decodes RNDIS packet views, copies frames into `FrameRing`, and resubmits the USB transfer immediately while `rx-inject` performs the BPF write.

### Why transmit uses one thread

With `BIOCIMMEDIATE=1`, BPF `read()` wakes on arrival and returns every queued frame in one call, while `DataChannel::SendFrames` submits bulk OUT transfers asynchronously without blocking. Reading a batch and submitting a batch on the same thread avoids an extra cross-core queue handoff.

### Why `kqueue` is not used for polling

Polling with a zero-timeout `kevent()` call on macOS costs several times more than a normal system call and consumes substantial CPU at high packet rates. Because each data-path thread already has a natural blocking operation, a `kqueue` loop adds overhead with no gain.

### Why `Runtime` owns a separate control thread

Synchronous `libusb` calls such as `libusb_control_transfer` return `LIBUSB_ERROR_BUSY` when invoked from the `libusb` event thread. `Runtime::Start()` spawns `control_thread_` so startup handshakes, keep-alive polling, and graceful `HALT` shutdown run synchronously on a dedicated non-event thread without blocking the CLI main thread or GUI UI thread.

### Why `THREAD_TIME_CONSTRAINT_POLICY` is not used

Real-time time-constraint scheduling targets strictly periodic renderers and resets normal QoS classes while demoting threads that overrun their computation budget. Because our data-path threads block unpredictably in I/O, standard `USER_INTERACTIVE` QoS is the appropriate mechanism. macOS provides no hard CPU core-pinning API on Apple Silicon, as `thread_affinity_policy` has no binding effect there.

## 5. Performance design

The primary constraint of the data path is system calls per frame rather than CPU cycles. System calls on macOS carry high fixed overhead compared to frame copies and lock-free ring operations, so every design choice reduces syscalls and USB round trips per frame:

| Optimization | Mechanism | Effect |
| --- | --- | --- |
| Batched BPF writes | `BIOCSBATCHWRITE` on macOS 14 and later, probed at runtime with per-frame fallback | One syscall per frame batch |
| TX multi-packet aggregation | Packs multiple `PACKET_MSG` records into one bulk OUT transfer | One USB round trip per frame batch |
| Large advertised `MaxTransferSize` | Requests 16 KiB by default in `INITIALIZE_MSG` | Lets compatible devices aggregate multiple frames per bulk IN |
| Batch-published SPSC ring | `FrameRing::BeginBatchWrite` and `BeginBatchRead` emit one release store per batch | Amortizes cross-core cache-line bounces across the batch |

### Why receive copies once instead of zero-copy

RX performs one `memcpy` per frame from the USB DMA buffer into a `FrameRing` slot. Passing USB transfer buffers directly to `rx-inject` would block immediate transfer resubmission and require larger buffer pools plus cross-thread return tracking, while copying a 1514-byte Ethernet frame takes a fraction of one syscall.

Zero-copy on TX is not possible. `struct bpf_hdr` occupies 20 bytes on LP64 and `feth` reserves 32 bytes of `tx_headroom`, while an RNDIS `PACKET_MSG` header requires 44 bytes.

### Cache-line alignment

`sysctl hw.cachelinesize` reports 128 bytes on Apple Silicon, not 64 bytes. Aligning SPSC ring indices to 64 bytes leaves producer and consumer indices sharing a 128-byte cache line and keeps false sharing active.

[cache.h](../include/tethernet/common/cache.h) hardcodes `kCacheLineSize` to `128` instead of using `std::hardware_destructive_interference_size`. Apple `libc++` defines `std::hardware_destructive_interference_size` as `256` bytes in `<new>`, which doubles memory padding and triggers cross-translation-unit ABI warnings.

## 6. Error handling

| Path | Mechanism | Rationale |
| --- | --- | --- |
| Initialization and control | `std::expected<T, Error>` | Startup failures reflect environment state such as missing devices or missing root; callers inspect errors explicitly without exceptions |
| Data hot path | Return counts and atomic counters | `Error` stores a `std::string`, and heap allocation is unacceptable at tens of thousands of packets per second |

`Error` records a domain, either `Generic`, `Errno`, `LibUsb`, or `Rndis`, a numeric code, and human-readable context rendered by `ToString()`. `Error::WithContext` prepends outer context using `detail::ContextSeparator()` so formatted error chains match the active message table.

RNDIS status code strings live solely in `StatusName` in `rndis/protocol.cc` to prevent duplicate lookup tables.

### User-facing strings and multi-language plumbing

User-facing text lives in [messages.def](../include/tethernet/common/messages.def) rather than inline string literals. An X-macro expansion builds both the `Msg` enum and the English lookup table from one source so missing entries fail to compile. English is the only shipped language today, while the `Language` enum, `TextIn`, `ParseLanguage`, `tn_set_language`, and XPC `setLanguage` plumbing remain in place so adding another language stays a bounded five-step change documented at the top of `messages.def`.

| Call site | Usage | Allocates |
| --- | --- | --- |
| `Tr(Msg::kFoo, args...)` | Formats strings with `std::vformat` semantics | Yes, returns `std::string` |
| `Text(Msg::kFoo)` | Looks up unformatted `string_view` | No, `noexcept` |
| `TETHERNET_INFO_TR(Msg::kFoo, ...)` | Leveled logging | Skipped when log level is disabled |

Calling `Tr()` on the data hot path breaks the no-allocation rule, so hot-path code uses only `Text()`. Compiling the table into the binary avoids `gettext` and `.mo` path-resolution failures across standalone CLI and LaunchDaemon executables. Because runtime `std::vformat` bypasses compile-time format-string checking, `tests/test_common_i18n.cc` verifies placeholder well-formedness and index contiguity across every entry in `messages.def`.

## 7. Backpressure strategy

| Location | Behavior when full | Rationale |
| --- | --- | --- |
| RX queue from USB to BPF | Drop and increment counter | `libusb` callbacks hold internal locks and cannot block |
| TX transfer pool from BPF to USB | Wait up to 50 ms via `WaitForSendCapacity`, then retry | Bulk OUT slots clear within microseconds while the 4 MiB BPF kernel buffer absorbs bursts; `BIOCGSTATS` reports any kernel drops visibly |
| RX while paused | Pause drain without dropping queued frames | Link resets are transient; queued frames transmit once resumed |
| TX while paused | Drop and increment counter | Devices discard in-flight packets during an RNDIS reset |

## 8. Teardown order

`libusb_close` unlinks pending transfers and clears `dev_handle` without running callbacks or freeing memory. Subsequent Darwin `USBInterfaceClose` aborts can still invoke `darwin_async_io_callback` on an internal `libusb` thread. Freeing transfer memory before all callbacks return causes a use-after-free.

`Runtime::Teardown()` and `UsbDataChannel::Shutdown()` enforce strict reverse-startup order:

1. `Bridge::Stop()` sets stop flags, calls `link_->Interrupt()` to unblock BPF `read()`, joins `rx-inject` and `tx-extract`, and calls `DataChannel::Shutdown()`.
2. `DataChannel::Shutdown()` sets its shutdown flag so callbacks stop resubmitting, cancels in-flight transfers, waits for the in-flight counter to reach zero, and frees transfers and buffers.
3. Close the BPF descriptor.
4. Destroy the `feth` pair.
5. `StateMachine::Stop()` clears the packet filter to `0` and sends `HALT_MSG`, then stops the interrupt notification listener.
6. Release USB interfaces and close the device handle.
7. Destroy the `libusb` context and stop the event thread.

Waiting for in-flight transfers to reach zero must never happen on the `libusb` event thread because callbacks run on that thread and would deadlock. If transfer reclamation times out, Tethernet intentionally leaks those buffers and logs an error rather than risking a use-after-free crash.

## 9. Testability

Every external hardware or privilege dependency sits behind a batch-granular interface:

| Interface | Production backend | Test backend |
| --- | --- | --- |
| `rndis::ControlChannel` | `usb::UsbControlChannel` | `testing::MockControlChannel` |
| `usb::DataChannel` | `usb::UsbDataChannel` | `testing::MockDataChannel` |
| `net::LinkBackend` | `net::BpfLink` | `net::LoopbackLink` |

Virtual dispatch runs once per frame batch rather than once per frame. That keeps call overhead to one virtual call per batch and lets state-machine, bridge, concurrency, and ThreadSanitizer tests run without a USB device or root privileges. Root `net.feth` tests skip unless you set `TETHERNET_ROOT_TESTS=1` as root.

## 10. Private ABI usage and risk

Tethernet uses three declarations missing from the public macOS SDK, isolated in [darwin_abi.h](../include/tethernet/net/darwin_abi.h):

| Private ABI | Purpose | Mitigation |
| --- | --- | --- |
| `struct ifdrv` | Parameter header for `SIOCSDRVSPEC` and `SIOCGDRVSPEC` | `static_assert` verifies size `40`, field offsets, and computed ioctl numbers |
| `struct if_fake_request` | `feth` peer pairing payload | Matches `if_fake_var.h` unchanged across macOS 11 through macOS 26 and backs `ifconfig fethN peer fethM`; `static_assert` pins size `160` |
| `BIOCSBATCHWRITE` and `BIOCSNOTSTAMP` | Optional BPF throughput optimizations | Probed at runtime via `ioctl`; failures fall back to per-frame writes and kernel timestamps |

## 11. Code conventions

Code formatting and naming follow `.clang-format` and the `readability-identifier-naming` rules in `.clang-tidy`:

| Item | Convention | Example |
| --- | --- | --- |
| Namespace | `lower_case` | `tethernet::rndis` |
| Type | `CamelCase` | `PacketMessageWriter` |
| Function and method | `CamelCase` | `MaxFrameBytes()` |
| Local variable and parameter | `lower_case` | `frame_length` |
| Private member | `lower_case_` | `bulk_in_endpoint_` |
| Constant and enum value | `k` plus `CamelCase` | `kPacketMsgHeaderBytes` |
| File name | `snake_case` | `packet_codec.h` |
| Message identifier | `k` plus module plus `CamelCase` | `kNetBpfBindFailed` |

Accessors use `CamelCase` so `readability-identifier-naming` enforces one uniform rule across methods. `performance-enum-size` stays disabled in `.clang-tidy` because wire-format enums must use an explicit `std::uint32_t` underlying type matching RNDIS 32-bit fields.
