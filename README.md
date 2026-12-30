# Tethernet

Tethernet is a user-space RNDIS driver for macOS. It replaces [HoRNDIS](https://github.com/jwise/HoRNDIS) on current macOS releases so you can share mobile internet over USB using either `Tethernet.app` or `tethernet-cli` without a kernel extension, DriverKit, System Integrity Protection changes, or Reduced Security.

## Compatibility

* **`Tethernet.app`.** macOS 14 Sonoma or later on Apple Silicon and Intel Macs.
* **`tethernet-cli`.** macOS 13.3 Ventura or later on Apple Silicon and Intel Macs.
* **Devices.** Android phones with USB tethering switched on, Linux `g_ether` or `u_ether` USB gadgets such as Raspberry Pi Zero and BeagleBone, and Windows Phones. macOS supports iPhones natively without Tethernet.

## Installation

### Homebrew

Install the desktop app or CLI tool from [justsrc/homebrew-tap](https://github.com/justsrc/homebrew-tap):

```bash
brew install justsrc/tap/tethernet
brew install justsrc/tap/tethernet-cli
```

Both formulae install `libusb` automatically and ship Apple Silicon bottles on supported macOS versions. Launch the app once with `open "$(brew --prefix)/opt/tethernet/Tethernet.app"` to create a Spotlight alias in `/Applications`, or `~/Applications` if `/Applications` is read-only. Before running `brew uninstall tethernet`, uninstall the helper from the **Manage** page.

### GitHub Releases

Prebuilt archives on [Releases](https://github.com/justsrc/Tethernet/releases) target Apple Silicon `arm64` only. On Intel Macs, install through Homebrew or [build from source](docs/BUILDING.md). `Tethernet.app` bundles `libusb`, whereas standalone `tethernet-cli` requires `brew install libusb`.

macOS flags browser downloads with Gatekeeper quarantine because the binaries are unsigned. Clear it before running:

```bash
xattr -d com.apple.quarantine tethernet-cli
xattr -dr com.apple.quarantine Tethernet.app
```

## Quick start

### Desktop app

1. Open `Tethernet.app`, click **Install the helper**, and enter an administrator password once.
2. Connect your phone with a USB data cable, unlock it, trust this Mac, and enable **USB tethering**.
3. Select the device on **Connection** and click **Connect**.
4. Switch to **Network**, leave **Automatic (DHCP)** selected, and click **Apply**. Enable **Route all traffic through this interface** before applying if Wi-Fi or Ethernet stays connected.

See [docs/GUI.md](docs/GUI.md) for all five workspace pages, Static IP options, menu bar mode, helper scripts, and update checks.

### Command line

```bash
tethernet-cli --list
sudo tethernet-cli
sudo ipconfig set feth0 DHCP
```

Press `Ctrl-C` to exit and destroy the virtual `feth` pair. See [docs/CLI.md](docs/CLI.md) for all 17 options, root permission details, routing commands, and `--stats` counters.

## Documentation

| Guide | Contents |
| --- | --- |
| [docs/GUI.md](docs/GUI.md) | Desktop app workflow, network configuration, menu bar mode, helper management, and updates |
| [docs/CLI.md](docs/CLI.md) | CLI flags, root permissions, DHCP routing commands, and statistics fields |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Error fixes, HoRNDIS migration comparison, sysctl checks, routing recovery, and FAQ |
| [docs/BUILDING.md](docs/BUILDING.md) | Build prerequisites, CMake options, C++ and Swift tests, sanitizers, and linting |
| [docs/DESIGN.md](docs/DESIGN.md) | System architecture diagram, `feth` and BPF model, module layers, concurrency, and ABI risks |
| [docs/RNDIS-PROTOCOL.md](docs/RNDIS-PROTOCOL.md) | Wire offsets, status codes, OIDs, state machine, and device quirks |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Tuning options, bottleneck diagnostics, and platform ceilings |
| [docs/GUI-ARCHITECTURE.md](docs/GUI-ARCHITECTURE.md) | XPC trust model, C ABI boundaries, and macOS 26 window constraints |
| [docs/GUI-SPIKE.md](docs/GUI-SPIKE.md) | Privilege escalation spike and rejected alternatives |
| [AGENTS.md](AGENTS.md) | Hardware measurements, conventions, CI structure, and pitfalls |

## Acknowledgements

Tethernet is a fork of [TetherKit](https://github.com/XiaoMiku01/TetherKit), created by [XiaoMiku01](https://github.com/XiaoMiku01). It uses [libusb](https://libusb.info/), tests with [doctest](https://github.com/doctest/doctest), and draws on [HoRNDIS](https://github.com/jwise/HoRNDIS) notes covering macOS RNDIS quirks. See [CONTRIBUTORS.md](CONTRIBUTORS.md) for contributors.

## License

Tethernet is released under the [MIT License](LICENSE). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party notices, including `libusb` under LGPL-2.1 and `doctest` under MIT.
