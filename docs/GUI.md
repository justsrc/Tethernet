# Graphical interface

`Tethernet.app` wraps the user-space RNDIS driver in a macOS window and menu bar interface. It delegates privileged virtual-interface, BPF, and IP configuration operations over XPC to `com.tethernet.helper` so the app itself runs as an ordinary unprivileged user.

See [BUILDING.md](BUILDING.md) to compile from source, [TROUBLESHOOTING.md](TROUBLESHOOTING.md) if an error appears, and [GUI-ARCHITECTURE.md](GUI-ARCHITECTURE.md) for XPC and C ABI internals.

## Quick start

1. Launch `Tethernet.app`, click **Install the helper**, and enter an administrator password once.
2. Connect your phone with a USB data cable, unlock it, trust this Mac, and enable **USB tethering**.
3. Open **Connection**, pick the detected device, and click **Connect**.
4. Switch to **Network**, leave **Automatic (DHCP)** selected, and click **Apply**. Turn on **Route all traffic through this interface** before clicking **Apply** if Wi-Fi or Ethernet stays connected and you want internet traffic to go over USB.

## Workspace pages

* **Connection.** Lists detected RNDIS devices, lets you rescan while disconnected, sets the requested MTU, and toggles **Adopt the MAC address the device reports**. When a device uses non-standard Android CDC descriptors, the status banner shows **Compatibility mode**.
* **Network.** Configures IPv4 on the created `feth` interface with **Automatic (DHCP)**, **Static IP**, or **Clear the configuration**, and reads active addresses, DNS servers, and route ownership back from macOS under **Currently effective** and **Primary default route**.
* **Throughput.** Graphs live **Down** and **Up** bit rates and packet rates alongside session totals, dropped frames, kernel BPF drops, and TX backpressure waits.
* **Log.** Displays live driver and helper messages with level filtering across **All**, **Debug**, **Info**, **Warning**, and **Error**, collapsed repeat counts, **Auto-scroll**, **Copy all log lines**, and **Clear the log**.
* **Manage.** Shows component versions for the app and `com.tethernet.helper`, exposes **Update the helper** when versions diverge after an upgrade, and offers **Uninstall the helper…**.

## DHCP and static IP configuration

* **Automatic (DHCP)** runs macOS `IPConfiguration` against the virtual interface so leases, scoped DNS servers, and scoped default routes appear automatically.
* **Static IP** validates the **IP address**, **Subnet mask** contiguity, optional **Router**, and up to 4 **DNS** entries as you type. Because macOS `IPConfiguration` publishes DNS automatically only for DHCP, Tethernet writes manual DNS servers best-effort and shows whatever resolver macOS accepted under **Currently effective**.
* Turning on **Route all traffic through this interface** switches the system default route to the tethered router. Leave it off to reach the tethered subnet while keeping Wi-Fi or Ethernet as your primary internet route.

## Menu bar and background helper

Closing the main window hides the Dock icon and switches `Tethernet.app` to the menu bar with live **Down** and **Up** throughput. Choose **Open the main window** from the menu bar popover to bring the window back.

Quitting `Tethernet.app` closes only the user interface; any active session keeps running inside `com.tethernet.helper` until you reopen the app and click **Disconnect**.

## Installation, helper scripts, and updates

### Finder alias for Homebrew installs

On Homebrew installs, launching `Tethernet.app` from `$(brew --prefix)/opt/tethernet/Tethernet.app` creates a Spotlight-searchable Finder alias in `/Applications`, or `~/Applications` if `/Applications` is not writable.

### Installing or removing the helper from Terminal

If in-app installation cannot run, use the scripts embedded inside the app bundle:

```bash
# Homebrew installation
sudo "$(brew --prefix)/opt/tethernet/Tethernet.app/Contents/Library/HelperTools/install-helper.sh"

# App copied into /Applications
sudo /Applications/Tethernet.app/Contents/Library/HelperTools/install-helper.sh
```

Replace `install-helper.sh` with `uninstall-helper.sh` to unregister the LaunchDaemon and remove `/Library/PrivilegedHelperTools/com.tethernet.helper`. Always uninstall the helper from the **Manage** page or via `uninstall-helper.sh` before running `brew uninstall tethernet`.

### Update checks

Choose **Check for Updates…** in the **Tethernet** menu to query GitHub Releases on demand, or let the silent daily check notify you when a newer release exists. Tethernet sends no telemetry. Because macOS Gatekeeper blocks unsigned apps from replacing themselves in place, upgrades use `brew upgrade tethernet` or a fresh source build.

Disable automatic daily update checks with:

```bash
defaults write com.tethernet.app updateCheckDisabled -bool YES
```
