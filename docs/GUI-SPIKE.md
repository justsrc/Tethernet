# GUI and privilege escalation feasibility spike

This document records the pre-implementation exploration that determined how to build a native Swift GUI on top of Tethernet and obtain root privileges safely under source distribution. Measured during the initial spike on macOS 26.6, Apple Silicon, Xcode 26.6, and Swift 6.3.3.

## 1. Summary of spike findings

| Capability | Conclusion at spike time | Evidence |
| --- | --- | --- |
| C ABI boundary | Did not exist yet | Zero `extern "C"` symbols; only C++23 headers and CLI |
| Direct Swift-to-C++ interop | Not feasible | `std::expected`, `std::span`, and abstract classes did not bridge cleanly |
| USB device enumeration | Works without root | Verified unprivileged |
| Creating `feth` | Requires root | Verified via `SIOCIFCREATE` |
| Static IP via `SIOCAIFADDR` | Works without `configd` interference | Address persisted without cleanup |
| Subnet and scoped default routes | Feasible via kernel routes | `RTF_IFSCOPE` coexisted with active interfaces |
| System DHCP client | Works on `feth` | `ipconfig set feth9 DHCP` reached `State: BOUND` |
| Scoped DNS and scoped default route | Set automatically by `ipconfig` DHCP | Verified in `scutil --dns` and `netstat -rn` |
| Global default route takeover | Requires explicit `route` switch when higher-priority networks exist | Verified while VPN and Wi-Fi were active |

## 2. Why `feth` has no IOKit node

`if_fake` interfaces are created via `SIOCIFCREATE` and `ifnet_attach` without registering an IOKit provider or `IONetworkInterface` node.

| Interface check | Observed output | Visible `feth` |
| --- | --- | --- |
| `IOKit IONetworkInterface` | `en0-en7, anpi0/1/3, vmenet0/1` | No |
| `NetworkInterfaces.plist` | `0` `feth` entries | No |
| `ipconfig getiflist` | `en4 en5 en6 bridge0 en0 en7` | Only when configured |
| `SC dynamic store` | `State:/Network/Interface/feth0/Link` | Present |

Because `configd` dynamic store tracks routing-socket and KEV events, read-only link state is visible, while `SCNetworkInterface` enumeration cannot see `feth` because it scans IOKit.

## 3. Three approaches ruled out

### 3.1 `SCPreferences` persistent network services

`SCNetworkInterfaceCopyAll()` enumerates IOKit nodes. Because `feth` has no IOKit node, `SCNetworkService` cannot wrap it without writing a kernel or DriverKit driver, which defeats Tethernet's user-space goal.

### 3.2 Writing `SCDynamicStore` keys directly

Injecting `State:/Network/Service/<uuid>/IPv4` and `/DNS` manually into the dynamic store failed because `IPMonitor` ignored those entries. Both `scutil --dns` and `PrimaryService` ignored hand-written entries because `IPMonitor` expects services registered by `IPConfiguration` or `Setup:`.

When `ipconfig set feth0 DHCP` runs instead, `IPConfiguration` publishes `State:/Network/Service/DHCP-feth0/{DHCP,DNS,IPv4}` through the normal path and `IPMonitor` adopts those keys immediately.

### 3.3 `SMAppService` for LaunchDaemon registration

`SMAppService` and `SMPrivilegedExecutables` verify caller and helper identities using code-signing designated requirements. Under source distribution and Homebrew builds, each machine compiles a different ad-hoc `cdhash`, so hardcoded designated requirements fail to match. `SMAppService` also routes approval through System Settings instead of an inline password dialog.

## 4. Chosen architecture

```mermaid
sequenceDiagram
    participant App as Tethernet.app, unprivileged user
    participant Helper as com.tethernet.helper, root via launchd

    Note over App: 1. C ABI preflight and USB device list without root
    Note over App: 2. AuthorizationCopyRights password prompt
    Note over App: 3. AuthorizationMakeExternalForm creates 32-byte token
    App->>Helper: Privileged XPC request + 32-byte token
    activate Helper
    Note over Helper: 4. AuthorizationCreateFromExternalForm
    Note over Helper: 5. AuthorizationCopyRights without interactionAllowed
    Note over Helper: 6. Run feth, BPF, and ipconfig operations
    Helper-->>App: Return operation result
    deactivate Helper
```

`launchd` starts `/Library/PrivilegedHelperTools/com.tethernet.helper` on demand via `MachServices` with no `KeepAlive`. Every privileged XPC request re-checks the user-confirmed `AuthorizationRef` rather than relying on code-signing certificates.

### Three critical authorization rules

1. Helper re-checks must never carry `interactionAllowed`, so unprivileged callers cannot pop system dialogs.
2. `AuthorizationFree` on the helper must never carry `destroyRights`, which would revoke the app's cached token.
3. Read-only probe methods must require no authorization so "helper missing" and "authorization denied" remain distinguishable errors.

### In-app helper installation via `AuthorizationExecuteWithPrivileges`

To avoid forcing users into Terminal to install the LaunchDaemon, `HelperInstaller` resolves `AuthorizationExecuteWithPrivileges` with `dlsym` at runtime and reuses the cached `AuthorizationRef` token. Because `/usr/libexec/security_authtrampoline` executes targets with `euid=0` and `ruid=<user>`, and shells drop `euid` on `euid != ruid`, AEWP invokes the helper binary with `--install` or `--uninstall`, which calls `setgid(0)` and `setuid(0)` before executing the embedded shell script. Because AEWP returns only a stdout pipe with no PID or exit code, the app verifies success via XPC probes.

## 5. Why authorization is not root

A successful `AuthorizationCopyRights` call creates an advisory credential without changing `uid` or `euid`. Calling `tn_feth_create()` inside the unprivileged app immediately after authorization still fails with `EPERM`. Only the resident `launchd` helper executes root operations after verifying the credential.

## 6. Network configuration capabilities

### 6.1 Kernel ioctls

* `SIOCAIFADDR` sets IPv4 addresses on `feth` without `configd` removing them, and automatically installs subnet routes.
* `RTF_IFSCOPE` supports per-interface scoped default routes alongside other active interfaces.

### 6.2 System DHCP client via `ipconfig`

`IPConfiguration` accepts `feth` directly once the interface pair is linked and up:

```bash
sudo ipconfig set feth9 DHCP
ipconfig getiflist
ipconfig getsummary feth9
```

Note that `ipconfig getiflist` lists only interfaces that currently hold a configured service, not all configurable interfaces. Even an unconfigured Thunderbolt Ethernet interface does not appear until configured.

Running `sudo ipconfig set feth0 DHCP` on an active pair instructs `IPConfiguration` to obtain a lease, publish scoped DNS in `scutil --dns`, install a `UGScIg` scoped default route, and publish `State:/Network/Service/DHCP-feth0/{DHCP,DNS,IPv4}`.

### 6.3 Global default route takeover

`feth0` does not override existing higher-priority default routes automatically. When Wi-Fi or a VPN stays connected, global traffic uses the tethered link after switching the default route:

```bash
sudo route -n change default "$(ipconfig getoption feth0 router)"
```

`ipconfig set` creates a temporary service outside System Settings that lasts until the next network configuration change. Teardown runs `sudo ipconfig set feth0 NONE`.

### 6.4 Impact on implementation

Using `ipconfig set <iface> DHCP` and `SIOCAIFADDR` / `ipconfig` avoided implementing a raw-BPF DHCP client in C++.

## 7. Packaging and shell findings

### Hardened Runtime and `libusb`

Developer-signed `.app` bundles enforce Library Validation under Hardened Runtime and reject Homebrew's ad-hoc signed `/opt/homebrew/opt/libusb/lib/libusb-1.0.0.dylib` due to mismatched Team IDs. Packaged `.app` bundles therefore embed a copy of `libusb-1.0.0.dylib` and rewrite load paths via `install_name_tool`.

### Re-signing after `install_name_tool`

Editing Mach-O load paths invalidates arm64 signatures, so macOS terminates the binary with `Killed: 9` unless you re-sign it afterward.

### `cp -a` versus `install` for versioned dylibs

`install` turns the `libtethernet.dylib` and `libtethernet.0.dylib` symlinks into separate files, which leaves `@rpath` lookups pointing at an unpatched file. `build-gui.sh` and `install-helper.sh` use `cp -a` to keep symlinks intact.

### Inspecting dependencies on the right binary

`libtethernet.dylib` links `libusb`, rather than the Swift executable linking it directly. Checking `otool -L` only on the executable misses the dependency.

### Bash UTF-8 identifier parsing with `${VAR}`

Under UTF-8 locales, bash reads non-ASCII punctuation lead bytes, such as `0xEF` from full-width characters, as valid identifier characters when unbraced:

```bash
echo "cleaned（items + $IFACE）"   # fails under set -u with IFACE?: unbound variable
```

All shell scripts use braced `${VAR}` expansions to prevent accidental variable-name merging.

### Deployment target and Homebrew `libusb`

[CMakeLists.txt](../CMakeLists.txt) enforces a minimum deployment floor of macOS 13.3 via `TETHERNET_MIN_MACOS_VERSION`, while leaving `CMAKE_OSX_DEPLOYMENT_TARGET` unset by default so local builds match the host macOS version and Homebrew `libusb` dylib without deployment-target mismatch warnings. Prebuilt CI binaries built on newer macOS runners depend on that runner's macOS and Homebrew `libusb` ABI.

## 8. Homebrew distribution constraints

* `brew services` DSL supports no `MachServices` key in `Library/Homebrew/service.rb`, and `brew install` runs unprivileged without write access to `/Library/LaunchDaemons`, so the app handles helper installation at runtime.
* Homebrew formulae install `Tethernet.app` into the Cellar prefix rather than `/Applications`. Because Homebrew postinstall sandboxing also blocks writing `/Applications` and symlinks are not indexed by Spotlight, `FinderAlias.swift` creates a bookmark alias in `/Applications` or `~/Applications` on first launch.
* Building formulas from source or shipping bottles without Gatekeeper quarantine allows ad-hoc signing without paid Developer ID notarization, whereas a Cask downloading prebuilt `.app` archives triggers Gatekeeper quarantine.

## 9. C API gap list from the spike

At spike completion, the C++ core lacked C bindings for snapshots, non-blocking startup, event and log queues, USB string descriptors, orphan cleanup, and hotplug wiring. All except hotplug wiring were subsequently implemented in [tethernet_c.h](../include/tethernet/capi/tethernet_c.h), documented in [GUI-ARCHITECTURE.md](GUI-ARCHITECTURE.md); USB device discovery continues to poll every 2 seconds while idle.

## 10. Verification commands

```bash
# Confirm feth does not appear in IOKit network interfaces
ioreg -c IONetworkInterface -r -d1 | grep '"BSD Name"' | sort -u

# Verify IPConfiguration accepts feth
sudo ifconfig feth9 create
sudo ipconfig set feth9 DHCP && ipconfig getiflist
sudo ipconfig set feth9 NONE && sudo ifconfig feth9 destroy

# Verify active link DHCP, DNS, and scoped routing
sudo ipconfig set feth0 DHCP
ipconfig getifaddr feth0
scutil --dns | grep -A3 feth0
netstat -rn -f inet | grep -E "^default"
ipconfig getsummary feth0 | grep -E "State|IsPublished|Router"
sudo ipconfig set feth0 NONE

# Verify direct SIOCAIFADDR address assignment on feth
sudo ifconfig feth9 create
sudo ifconfig feth9 inet 10.99.99.1 netmask 255.255.255.0 up
netstat -rn -f inet | grep 10.99.99
sudo ifconfig feth9 destroy

# Confirm Homebrew service DSL lacks MachServices
grep -i machservice /opt/homebrew/Library/Homebrew/service.rb
```

The `!` flag in `netstat -rn` output marks `RTF_IFSCOPE` scoped interface routes rather than an error.
