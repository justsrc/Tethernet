# Tethernet

macOS ships no RNDIS driver. Tethernet is a user-space RNDIS driver written in C++23 that exposes Android phones in USB tethering mode, Windows Phones, and Linux USB gadgets as standard macOS network interfaces. It replaces HoRNDIS on current macOS releases and runs on Apple Silicon and Intel Macs without a kernel extension, DriverKit, System Integrity Protection changes, or an Apple Developer account. You can use the `Tethernet.app` desktop app or the `tethernet-cli` command-line tool.

* **USB layer.** Tethernet runs asynchronous bulk transfers through [libusb](https://libusb.info/) and implements a full host-side RNDIS state machine.
* **Network layer.** Tethernet creates a macOS `feth` virtual interface pair through `if_fake` and reads and writes raw Ethernet frames over BPF.

## Compatibility

* **Tethernet.app.** macOS 14 Sonoma or later on Apple Silicon and Intel Macs.
* **tethernet-cli.** macOS 13.3 Ventura or later on Apple Silicon and Intel Macs.
* **Devices.** Android phones with USB tethering enabled, Linux `g_ether` or `u_ether` USB gadgets such as Raspberry Pi Zero and BeagleBone, and Windows Phones. iPhones work out of the box on macOS and do not need Tethernet.
* **macOS security.** SIP remains enabled, and Apple Silicon Macs remain at Full Security.

## Coming from HoRNDIS?

If [HoRNDIS](https://github.com/jwise/HoRNDIS) stopped working after a macOS upgrade, or appears as "Disabled Software" with no Allow button on Apple Silicon, Tethernet replaces it.

| | HoRNDIS | Tethernet |
| --- | --- | --- |
| Kind of software | Kernel extension | User-space program |
| Apple Silicon | Requires Reduced Security in Recovery and a reboot to load | Runs under Full Security as an ordinary app |
| SIP | Often requires weakening SIP | Leaves SIP untouched |
| After a macOS upgrade | May stop loading until re-approved or rebuilt | Keeps working with nothing to re-approve |
| Worst-case failure | Kernel panic | Process exits |
| Upstream status | Latest release is 9.2 from August 2018; ["MacOS Sonoma not supported"](https://github.com/jwise/HoRNDIS/issues/169) remains open | Maintained |

Tethernet avoids both third-party kernel extensions and Apple Network Extensions, which require a paid Apple Developer account and system extension approval. Instead, it speaks RNDIS over `libusb` in user space and passes Ethernet frames to macOS through a `feth` virtual interface pair. Two trade-offs apply. You must start `Tethernet.app` or `tethernet-cli` to create the interface, though the privileged background helper keeps the connection alive if you quit the GUI, and user-space packet copies cap throughput below the raw USB link rate.

## Installation

### Homebrew

Install either component from the [justsrc/homebrew-tap](https://github.com/justsrc/homebrew-tap) tap:

```bash
# GUI app for macOS 14 or later
brew install justsrc/tap/tethernet

# Command-line tool for macOS 13.3 or later
brew install justsrc/tap/tethernet-cli
```

Both formulae install `libusb` automatically. They provide prebuilt Apple Silicon bottles on supported macOS versions and build from source otherwise.

Launch the GUI with:

```bash
open "$(brew --prefix)/opt/tethernet/Tethernet.app"
```

On first launch, Tethernet creates a Finder alias in `/Applications`, or `~/Applications` if `/Applications` is not writable, so Spotlight can find and open it. The app then guides you to click **Install the helper** and confirm once with an administrator password. If you uninstall the Homebrew formula later, uninstall the helper on the app's **Manage** page first, then run `brew uninstall tethernet`.

### GitHub Releases

When prebuilt archives are published on [Releases](https://github.com/justsrc/Tethernet/releases), they target Apple Silicon `arm64` only. Intel Macs must install through Homebrew or build from source.

Browser downloads carry a macOS Gatekeeper quarantine attribute because the binaries are unsigned. Clear it before running:

```bash
xattr -d com.apple.quarantine tethernet-cli
xattr -dr com.apple.quarantine Tethernet.app
```

`Tethernet.app` bundles `libusb` inside the app. If you download the standalone `tethernet-cli` archive, install `libusb` with `brew install libusb` first. For source builds without quarantine attributes, see [docs/BUILDING.md](docs/BUILDING.md).

## Graphical interface

### Quick start

1. Launch `Tethernet.app`, click **Install the helper**, and enter an administrator password once.
2. Connect your device with a USB data cable, unlock it, trust this Mac, and enable **USB tethering**.
3. On the **Connection** page, select your device and click **Connect**.
4. Switch to the **Network** page, leave **Automatic (DHCP)** selected, and click **Apply**. If Wi-Fi or Ethernet stays connected and you want internet traffic to go through the phone, enable **Route all traffic through this interface** before clicking **Apply**.

### How the app works

* **Five workspace pages.** The sidebar provides **Connection**, **Network**, **Throughput**, **Log**, and **Manage** pages, with MTU and device-MAC controls under **Connection** and real-time counters and logs under **Throughput** and **Log**.
* **Unprivileged UI and XPC helper.** `Tethernet.app` runs as your normal user account with no entitlements and delegates privileged `feth`, BPF, and IP configuration calls over XPC to `com.tethernet.helper`, started on demand by `launchd`.
* **Automatic (DHCP) and Static IP.** DHCP uses macOS `IPConfiguration` for leases, DNS, and scoped routing. Static IP validates addresses and netmask contiguity as you type and reads back active settings from macOS under **Currently effective**.
* **Menu bar and background mode.** Closing the main window hides the Dock icon and keeps live upload and download rates in the menu bar. Quitting the app leaves an active connection running in `com.tethernet.helper` until you reopen the app and click **Disconnect**.
* **Helper maintenance.** After upgrading `Tethernet.app`, the **Manage** page prompts you to click **Update the helper** so `/Library/PrivilegedHelperTools/com.tethernet.helper` matches the app. It also offers **Uninstall the helper…**. For terminal installation or removal without a git checkout, run `install-helper.sh` or `uninstall-helper.sh` inside `Tethernet.app/Contents/Library/HelperTools/`.
* **Update checks.** Choose **Check for Updates…** in the **Tethernet** menu to query GitHub Releases on demand, or rely on the silent daily check with no telemetry. Because Gatekeeper blocks unsigned apps from replacing themselves, upgrades go through `brew upgrade tethernet` or a source rebuild. Disable automatic checks with `defaults write com.tethernet.app updateCheckDisabled -bool YES`.

See [docs/GUI-ARCHITECTURE.md](docs/GUI-ARCHITECTURE.md) for process and XPC internals.

## Command-line tool

Run `tethernet-cli` for terminal or headless setups:

```bash
# List detected RNDIS devices without root
tethernet-cli --list

# Start the driver and print the created interface name, such as feth0
sudo tethernet-cli

# In another terminal, acquire a DHCP lease on the printed interface
sudo ipconfig set feth0 DHCP
ipconfig getifaddr feth0

# Optional: switch the global default route if Wi-Fi or Ethernet stays connected
sudo route -n change default "$(ipconfig getoption feth0 router)"
```

Press `Ctrl-C` to exit RNDIS mode and destroy the virtual interface pair. See [docs/CLI.md](docs/CLI.md) for all 17 flags, why root is needed for `feth` and BPF while USB discovery is unprivileged, `--stats` output fields, and environment variables. See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) when something fails.

## Architecture

```text
┌────────────────────────────── macOS kernel ───────────────────────────────┐
│                                                                           │
│   IP stack / routing / DHCP client                                        │
│        │                                                                  │
│        ▼                                                                  │
│   ┌─────────┐    if_fake peer pair    ┌─────────┐                         │
│   │  feth0  │ ◄─────────────────────► │  feth1  │                         │
│   │(system) │                         │(driver) │                         │
│   └─────────┘                         └────┬────┘                         │
│    IP + routes                             │ BPF                          │
└────────────────────────────────────────────┼──────────────────────────────┘
                                             │ read() / write() raw Ethernet frames
┌────────────────────────────────────────────┼──────────────────────────────┐
│   Tethernet (user space)                   │                              │
│                                            ▼                              │
│   ┌─────────────────────── data path bridge ──────────────────────────┐   │
│   │ TX: BPF batch read -> coalesce -> RNDIS_PACKET_MSG -> bulk OUT    │   │
│   │ RX: bulk IN -> split RNDIS_PACKET_MSG -> SPSC queue -> BPF write  │   │
│   └────────────────────────────────┬──────────────────────────────────┘   │
│                                    │                                      │
│   ┌───────── RNDIS state machine ──┴───────┐                              │
│   │ INITIALIZE / QUERY / SET / KEEPALIVE / │                              │
│   │ RESET / INDICATE_STATUS / HALT         │                              │
│   └────────────────────┬───────────────────┘                              │
│                        │                                                  │
│   ┌────────────────────┴─── libusb ───────────────────┐                   │
│   │ control:      SEND_ENCAPSULATED_COMMAND /         │                   │
│   │               GET_ENCAPSULATED_RESPONSE           │                   │
│   │ notification: interrupt IN (RESPONSE_AVAILABLE)   │                   │
│   │ data:         bulk IN / bulk OUT (async, pooled)  │                   │
│   └────────────────────────┬──────────────────────────┘                   │
└────────────────────────────┼──────────────────────────────────────────────┘
                             │ USB
                      ┌──────┴───────┐
                      │ RNDIS device │
                      └──────────────┘
```

## Documentation

### User and build guides

| Document | Contents |
| --- | --- |
| [docs/CLI.md](docs/CLI.md) | Complete CLI options, root permission breakdown, `--stats` counters, and locale rules. |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Verbatim error lookup, GUI and CLI fixes, sysctl checks, routing recovery, and FAQ. |
| [docs/BUILDING.md](docs/BUILDING.md) | Build prerequisites, CMake options, C++ and Swift test runs, sanitizers, and linting. |

### Architecture and engineering notes

| Document | Contents |
| --- | --- |
| [docs/DESIGN.md](docs/DESIGN.md) | Overall design, `feth` and BPF architecture, module layering, concurrency, teardown order, and private ABI risks. |
| [docs/RNDIS-PROTOCOL.md](docs/RNDIS-PROTOCOL.md) | RNDIS wire offsets, status codes, OIDs, state machine, and device quirks. |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Tuning knobs, bottleneck diagnosis, and known platform limits. |
| [docs/GUI-ARCHITECTURE.md](docs/GUI-ARCHITECTURE.md) | GUI process and trust model, XPC design, UI constraints, and scope. |
| [docs/GUI-SPIKE.md](docs/GUI-SPIKE.md) | Privilege escalation spike and the three alternatives ruled out. |

Verified platform measurements, build conventions, CI overview, and pitfalls live in [AGENTS.md](AGENTS.md).

## Acknowledgements

Tethernet builds on [XiaoMiku01/TetherKit](https://github.com/XiaoMiku01/TetherKit), created by [XiaoMiku01](https://github.com/XiaoMiku01). The core C++23 RNDIS host implementation, `feth` and BPF link layer, SwiftUI interface, LaunchDaemon XPC helper model, and protocol documentation originated there. This repository continues development as Tethernet in English.

Thanks to upstream and fork contributors whose commits are part of this codebase:

* [Panth Patel](https://github.com/PanthPtl2005) for fixing quarantined LaunchDaemon plist installation on macOS 27.
* [Arpit Khandelwal](https://github.com/Arpit-Khandelwal) for scoping helper ownership changes in `/Library/PrivilegedHelperTools` to Tethernet files.

Thanks also to the [libusb](https://libusb.info/) and [doctest](https://github.com/doctest/doctest) maintainers, and to [HoRNDIS](https://github.com/jwise/HoRNDIS) for documenting macOS RNDIS quirks before user-space replacements existed.

## Licenses

Tethernet is licensed under the [MIT License](LICENSE). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party notices and license texts, including `libusb` under LGPL-2.1 and `doctest` under MIT.
