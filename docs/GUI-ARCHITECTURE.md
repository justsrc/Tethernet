# GUI implementation notes

This document records how the Tethernet graphical interface is structured and which invariants code changes must preserve. Read [GUI-SPIKE.md](GUI-SPIKE.md) alongside this document before modifying GUI, helper, or C ABI code.

## 1. Process and trust model

```text
+---------------------------------------------------+         +-------------------------------------------+
|  Tethernet.app, unprivileged user                 |         |  com.tethernet.helper, root               |
|                                                   |   XPC   |                                           |
|  - SwiftUI interface                              | ------> |  - holds the RNDIS session                |
|  - prompts system auth dialog for a credential    |         |  - creates and destroys feth, opens BPF   |
|  - polls snapshots on a timer to update the UI    | <------ |  - configures IP via ipconfig and route   |
|  - never opens USB or network interfaces directly |         |  - re-checks the credential on every call |
+---------------------------------------------------+         +-------------------------------------------+
                                                                    ^
                                                                    | started on demand via MachServices
                                                              +-----+------+
                                                              |  launchd   |
                                                              +------------+
```

The helper gains root from `launchd`, not from the user touching a password or fingerprint dialog. Any local process able to reach `com.tethernet.helper` can send XPC messages, so the helper authenticates callers on every privileged method by restoring and re-checking the externalized `AuthorizationRef` passed from `Tethernet.app`.

Security rests on credential re-checking rather than code-signature verification. `SMJobBless` and `SMAppService` bind caller and helper with designated requirements tied to signing certificates, which breaks for local and Homebrew source builds because every machine produces a different ad-hoc cdhash. Authorization credential re-checking works uniformly across source builds and packaged releases.

`AuthorizationCopyRights` does not elevate process UID or EUID. It issues an authorization token proving the user approved the request, which `Tethernet.app` hands over XPC to the already-resident root helper for verification.

## 2. Directory layout

```text
include/tethernet/capi/tethernet_c.h   extern "C" boundary for the library
src/capi/                              C ABI implementation
|-- capi_support.{h,cc}                UTF-8 bounded copies, error conversion, feth name check
|-- core_foundation_support.{h,cc}     RAII wrappers for CoreFoundation and SCDynamicStore
|-- environment.cc                     version, sysctl preflight, device enumeration
|-- log_ring.cc                        fixed-size log ring buffer
|-- net_config.cc                      DHCP, static IP, SCDynamicStore DNS, and state read-back
|-- orphan_cleanup.cc                  on-disk feth registry and orphan teardown
|-- process_runner.{h,cc}              posix_spawn runner with argv arrays
`-- session.cc                         session lifecycle, status snapshots, event polling

gui/
|-- Package.swift                      SwiftPM manifest
|-- Sources/
|   |-- CTethernet/                    module map and symlink to tethernet_c.h
|   |-- TethernetIPC/                  XPC protocol, Codable models, Authorization, L10n strings
|   |-- TethernetCore/                 Swift wrappers around tn_* C ABI functions
|   |-- TethernetHelper/               com.tethernet.helper LaunchDaemon and AEWP installer mode
|   |-- TethernetUIModel/              SidebarPage and ButtonTurn models tested separately
|   `-- TethernetApp/                  SwiftUI app views and MainWindowManager
|-- Tests/TethernetIPCTests/           Authorization, HelperConstants, and LocalizationTests
|-- Tests/TethernetUIModelTests/       SidebarPage and ButtonTurn tests
|-- Resources/                         App-Info.plist, AppIcon.icns, LaunchDaemon plist
`-- Scripts/                           build-gui.sh, install-helper.sh, uninstall-helper.sh
```

## 3. Data flow

| Direction | Mechanism | Period |
| --- | --- | --- |
| Library to helper status | `tn_session_status_get` copies a snapshot | On demand per XPC poll |
| Library to helper events | `tn_session_poll_events` drains the event ring | Piggybacked on status polls |
| Library to helper logs | `tn_drain_logs` drains the log ring | Every `drainFeed` call |
| Helper to app | XPC carrying JSON-encoded `Codable` payloads | 500 ms active or visible; 2 s background idle |

No callbacks cross the C or XPC boundaries. Because library callbacks fire on the `libusb` event thread or `Runtime` control thread, crossing language boundaries would require thread marshaling and risk re-entrancy deadlocks if a handler invoked `Stop()`. Instead, `libtethernet` queues status, events, and logs internally, and the helper and app poll them.

## 4. Implementation constraints

### 4.1 C ABI

* **Caller-owned fixed buffers.** Output fills caller-provided fixed structs except for `tn_session_t*`, which pairs `tn_session_create` and `tn_session_destroy`.
* **UTF-8 boundary truncation.** Error messages can carry multi-byte UTF-8 characters. Both `CopyText` in `capi_support.h` and `CInterop.swift` truncate at UTF-8 code point boundaries instead of raw byte indices so `String(cString:)` never decodes replacement characters.
* **Enum alignment.** `session.cc` casts between C++ and C enums directly and locks numeric equality with `static_assert`. Inserting an enumerator into the middle of either enum silently breaks status mapping unless both sides update together.
* **Member destruction order in `tn_session`.** `events` must precede `runtime` in `struct tn_session` so `~unique_ptr<Runtime>()` stops and joins the control thread before `EventRing` is destroyed.

### 4.2 Runtime threading model

`Runtime::Start()` spawns `control_thread_`, which runs startup negotiation, periodic keep-alive polling, and teardown. Keeping all `StateMachine` calls on that one non-event thread avoids `LIBUSB_ERROR_BUSY` from `libusb` synchronous transfers while preventing `Start()` from blocking UI threads.

Host callers read state solely through `Runtime::Snapshot()`. Reading component pointers directly races against `Teardown()`. `RequestStop()` sets an async-signal-safe atomic observed within at most 250 ms, while `Stop()` wakes the control thread condition variable immediately.

### 4.3 Interface configuration

* **Use `ipconfig` rather than bare `SIOCAIFADDR`.** Bare ioctl addresses work in the kernel, yet `configd` ignores them so no service, scoped DNS, or scoped default route appears. Invoking `ipconfig set` creates a properly registered temporary service adopted by `IPMonitor`.
* **Run external tools via `posix_spawn` with argv arrays.** Never pass commands through `/bin/sh`.
* **Drain pipes before `waitpid`.** Reading child output after `waitpid` deadlocks if output fills the 64 KiB pipe buffer.
* **Validate interface names against `feth<digits>`.** `IsValidFethName` rejects all other interface names so bad inputs cannot touch `en0` or other physical interfaces.
* **Keep `SCDynamicStore` open for process lifetime.** Dynamic store entries belong to the session handle that wrote them and disappear when that handle closes.

### 4.4 Authorization re-checking

Implemented in [Authorization.swift](../gui/Sources/TethernetIPC/Authorization.swift):

1. Helper re-checks never pass `.interactionAllowed`, so unprivileged processes cannot trigger password prompts via XPC.
2. `AuthorizationFree` on the helper never passes `.destroyRights`, so it keeps the app's cached credential valid.
3. Unprivileged probe methods `helperVersion`, `environment`, `listDevices`, `sessionStatus`, `queryNetwork`, `drainFeed`, and `setLanguage` do not check authorization so missing-helper and denied-authorization errors stay distinct.
4. The 32-byte `AuthorizationMakeExternalForm` output is only a lookup key into `securityd`. Releasing `AuthorizationToken` on the app before the XPC call returns invalidates the token and makes the helper report `errAuthorizationDenied`, `-60005`. `AuthorizationBroker.withAuthorization` uses `withExtendedLifetime` to keep the token alive through the reply, verified by `AuthorizationTests`.

Because `system.privilege.admin` sets `shared: false` and `timeout: 300`, `AppModel` caches one `AuthorizationToken` across requests. Within 5 minutes, connecting, configuring IP, and disconnecting need only one password prompt. Once expired, the helper reply flags authorization failure, and `AppModel` clears the cache and prompts again.

### 4.5 Password prompt limitation

`AuthorizationCopyRights` prompts with a password dialog on macOS and has no Touch ID biometric option. Reading `SecurityAgent` prompts and `AuthorizationTags.h` confirms `LAContext` cannot produce an externalized `AuthorizationRef` for the helper to re-check. Token caching minimizes prompts instead of bypassing `AuthorizationRef`.

### 4.6 XPC interface revision

`HelperConstants.protocolRevision` increments whenever `TethernetHelperProtocol` changes. It is currently `3`. Revision `1` was initial, `2` added authorization-failure flags to privileged replies, and `3` added `setLanguage`. Encoding the revision in the `helperVersion` reply as `"3|<version>"` lets the app detect older helpers even when those helpers lack newly added XPC methods.

### 4.7 Swift client and window lifecycle

* **Guard `CheckedContinuation` against double fulfillment.** XPC connections can invoke both error and reply handlers on disconnect; `HelperClient` wraps every call in `ContinuationGuard`.
* **Discard invalidated `NSXPCConnection` instances.** Reusing a broken cached connection causes every later call to fail even after `launchd` is ready.
* **Dispatch slow operations off the XPC queue.** Session startup and DHCP lease polling up to 10 seconds run on `lifecycleQueue` and `networkQueue` in `HelperService` so `sessionStatus` polls remain responsive.
* **Compute throughput rates from library monotonic time.** Using `monotonicNanos` deltas in `SessionStatus` avoids timer-jitter inflation from UI polling intervals.
* **Scan fixed C char arrays safely.** `CInterop.swift` scans to NUL or buffer capacity instead of calling `String(cString:)` on potentially full fixed arrays.
* **Convert C enum widths explicitly.** Non-negative C enums bridge to Swift as `UInt32` while struct fields use `Int32`.
* **Manage the main window in `MainWindowManager`.** Owning an `NSWindow` directly avoids SwiftUI `Window` scene recreation during menu-bar mode transitions and lets `Package.swift` pass `-platform_version macos 14.0.0 26.5.0` so macOS 26 renders standard window controls while keeping `minos` at `14.0`. Closing the window calls `orderOut` and switches to accessory mode; reopening restores `.regular` policy before ordering front.
* **Adaptive polling.** `AppModel` polls every 500 ms while a session is active or the window is visible, slows to 2 seconds when idle in the background, and refreshes immediately when the window reopens.

### 4.7b Interface language and SwiftUI updates

String tables live compiled inside Swift in [Localization.swift](../gui/Sources/TethernetIPC/Localization.swift) and [LocalizedStrings.swift](../gui/Sources/TethernetIPC/LocalizedStrings.swift) rather than `.lproj` bundles. Because `com.tethernet.helper` is installed as a standalone binary in `/Library/PrivilegedHelperTools` without an accompanying bundle, compiled strings guarantee identical lookup across `swift build`, `Tethernet.app`, and `com.tethernet.helper`.

English is the only shipped language today, while `Language`, `L10n.apply`, `tn_set_language`, and XPC `setLanguage` remain wired so adding a language follows the checklist at the top of `messages.def` and `LocalizedStrings.swift`. Whenever the language changes, `AppModel.applyLanguage` updates `L10n`, `libtethernet`, and the helper together.

Because global table lookups do not notify `@Observable`, `AppModel.languageRevision` increments on change and attaches `.id(model.languageRevision)` to `MainWindowRoot` and `MenuBarPanel`. Menu items inside `.commands` wrap in `AppMenuItems` and `FileMenuItems` views reading `languageRevision` so menu labels update together, and static authorization prompt properties are computed rather than `static let`.

### 4.8 Packaging with `build-gui.sh`

* **Copy shared libraries with `cp -a`.** `libtethernet.dylib` and `libtethernet.0.dylib` are symlinks; `install` turns symlinks into distinct files so `install_name_tool` misses the symlink target loaded at runtime.
* **Re-sign after `install_name_tool`.** Modifying Mach-O load commands invalidates arm64 code signatures, so macOS kills the binary on launch unless you re-sign it.
* **Inspect `libtethernet.dylib` for `libusb`.** `libusb` links against `libtethernet.dylib`, not the Swift executable directly.
* **Strip build-directory rpaths.** Removing the development `build/lib` rpath prevents packaged `.app` bundles from loading local build artifacts instead of embedded frameworks.
* **Brace shell variables before non-ASCII text.** Always write `${VAR}` so UTF-8 lead bytes cannot merge into bash variable identifiers.

### 4.9 One-click privileged helper installation

When `com.tethernet.helper` is absent or its protocol revision mismatches, `Tethernet.app` runs the embedded `install-helper.sh` or `uninstall-helper.sh` scripts from `Contents/Library/HelperTools/` using `AuthorizationExecuteWithPrivileges` resolved via `dlsym`. Reusing the app's cached `AuthorizationToken` avoids repeated password prompts inside the 5-minute cache window.

Because `AuthorizationExecuteWithPrivileges` launches children with effective UID `0` and real UID equal to the caller, bash would drop effective UID back to the user UID if invoked on a shell script directly. Instead, `TethernetApp` invokes `com.tethernet.helper` with `--install` or `--uninstall`, and [InstallerMode.swift](../gui/Sources/TethernetHelper/InstallerMode.swift) merges `stderr` into `stdout`, calls `setgid(0)` and `setuid(0)`, and executes the script with `execv`. The app verifies completion via XPC probes rather than exit status, because AEWP provides only a stdout pipe.

### 4.10 Update checks

[UpdateChecker.swift](../gui/Sources/TethernetApp/UpdateChecker.swift) queries GitHub's public `releases/latest` endpoint against the version injected into `Info.plist` from `CMakeLists.txt`. Because unsigned apps cannot overwrite themselves past Gatekeeper quarantine, the app only notifies and points users to `brew upgrade tethernet` or source rebuilds. Automatic checks run at most once every 24 hours, and you can disable them with `defaults write com.tethernet.app updateCheckDisabled -bool YES`.

### 4.11 Instant page switching and keyboard navigation

Sidebar page switches suppress SwiftUI scale and fade transitions using three coordinated mechanisms:

1. `SidebarRow` uses `InstantButtonStyle`, a `PrimitiveButtonStyle` with `.transaction { $0.animation = nil }` and `TapGesture`. This stops macOS 26 default button activation from creating an animated transaction context.
2. `ButtonTurn.write` hops mouse and keyboard state updates onto `DispatchQueue.main.async` inside an instant `Transaction`, while `SidebarShell` applies `.transition(.identity)` on content branches.
3. `MainWindowManager` sets `hosting.sizingOptions = []` before attaching `contentView`, omits `.resizable`, and idempotently pins `minSize` and `maxSize` in `windowDidBecomeMain` and `windowDidResize` so content-height changes across pages do not animate window frames on macOS 26.

Two platform rules govern accessibility and keyboard navigation:

* **VoiceOver `AXPress` synchronous writes.** When `NSApp.currentEvent` is `nil` or inside an out-of-process accessibility turn, macOS 26.5 drops blocks dispatched to `DispatchQueue.main.async`. `ButtonTurn.writeDirect` writes synchronously for `.accessibilityAction(.default)` on sidebar rows and log controls.
* **Full Keyboard Access versus standard keyboard navigation.** `SelfAccessibility.isFullKeyboardAccessOn` reads `com.apple.universalaccess` rather than `NSApp.isFullKeyboardAccessEnabled` or `AppleKeyboardUIMode`. With FKA off, `SidebarMainWindow.performKeyEquivalent` claims bare Up and Down arrow keys whenever the first responder is not an editable `NSTextView`, while Tab cycles between the selected sidebar row and page controls. With FKA on, all rows stay focusable, Space triggers `AXPress`, and Return resolves either via system-wide accessibility focus or the focused row's `.onKeyPress(.return)`.

Because SwiftUI transitions do not appear as `CALayer` animations, automated verification checks synthetic click frame sequences via `UiSelfCapture` rather than probing `CAAnimation` keys.

## 5. Implemented scope and known limitations

### Implemented capabilities

| Capability | Location |
| --- | --- |
| Environment preflight for root, sysctls, and MTU cap | `tn_check_environment` |
| USB device discovery and string descriptor backfill | `tn_list_devices` |
| Non-blocking session lifecycle, snapshots, and events | `tn_session_*` |
| Ring-buffered log capture and polling | `tn_drain_logs` |
| DHCP, static IP, configuration clearing, and state read-back | `tn_net_apply`, `tn_net_clear`, `tn_net_query` |
| Orphan `feth` cleanup via `/var/run/tethernet-interfaces` | `tn_cleanup_orphan_interfaces` |
| LaunchDaemon helper with `AuthorizationRef` verification | [HelperService.swift](../gui/Sources/TethernetHelper/HelperService.swift) |
| In-app helper install, version-mismatch update, and uninstall | [HelperInstaller.swift](../gui/Sources/TethernetApp/HelperInstaller.swift) |
| Manual and daily update checks against GitHub Releases | [UpdateChecker.swift](../gui/Sources/TethernetApp/UpdateChecker.swift) |
| Automatic Finder alias maintenance in `/Applications` | [FinderAlias.swift](../gui/Sources/TethernetApp/FinderAlias.swift) |
| Five-page sidebar UI covering Connection, Network, Throughput, Log, and Manage | [SidebarShell.swift](../gui/Sources/TethernetApp/Views/SidebarShell.swift) |
| Live rate menu bar status item and background mode | [MenuBarPanel.swift](../gui/Sources/TethernetApp/Views/MenuBarPanel.swift) |

### Known limitations

| Item | Explanation |
| --- | --- |
| Static-IP DNS unverified end to end | `IPConfiguration` publishes DNS automatically only in DHCP mode. In static mode, Tethernet writes dynamic-store DNS keys best-effort and displays the active resolver read back by `tn_net_query` under **Currently effective**. |
| Password-only privilege prompts | macOS `AuthorizationCopyRights` has no Touch ID option; token caching limits prompts to once per 5 minutes. |
| Polling-based USB hotplug | `Context::SupportsHotplug()` exists in `tn_usb` without GUI wiring; `AppModel` refreshes device lists every 2 seconds while idle. |
| IPv4 network configuration only | `NetworkConfigurator` and `tn_net_apply` configure IPv4 only. |
| Single active session | `HelperService` manages one active session at a time. |
| English-only shipped strings | Multi-language plumbing stays compiled in place while only English strings ship today. |

## 6. Build, install, and troubleshooting

See [BUILDING.md](BUILDING.md) for source builds and [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for user recovery steps.

| Symptom | Where to check |
| --- | --- |
| App stays on `"The privileged helper must be installed"` | `launchctl print system/com.tethernet.helper` |
| Helper fails to start or crashes | `/var/log/tethernet-helper.log` |
| Connection or RNDIS handshake fails | Copy output from the **Log** page |
| Packaged `.app` still links `/opt/homebrew` `libusb` | `otool -L dist/Tethernet.app/Contents/Frameworks/libtethernet*.dylib` |
| `"Cannot restore the authorization credential (-60005)"` | App released `AuthorizationToken` before the XPC call returned |
| `"The privileged helper needs updating"` | Click **Update the helper** in the app or run `install-helper.sh` |
| `"This copy of Tethernet carries no installer payload"` | Running bare `swift run` binary instead of `dist/Tethernet.app`; run `sudo ./gui/Scripts/install-helper.sh` |
