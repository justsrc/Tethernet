# Troubleshooting and FAQ

This guide covers device detection, permission, helper, networking, and throughput issues for `Tethernet.app` and `tethernet-cli`.

## USB and device detection

### No RNDIS device detected or `--list` finds nothing

1. Replace the USB cable with one wired for data. Many charging cables omit data lines.
2. Enable **USB tethering** in the device settings. Many phones reset USB tethering to off whenever the cable disconnects.
3. Unlock the phone and accept the prompt to trust this Mac. Android devices often hide their RNDIS interface while locked.
4. Run `system_profiler SPUSBDataType` in Terminal to verify whether macOS sees the USB hardware.

### `failed to claim the RNDIS data interface ... LIBUSB_ERROR_ACCESS`

Another driver or user-space process holds exclusive access to the USB interface.

* Check if a third-party kernel extension such as HoRNDIS is loaded, then unload or uninstall it.
* Check that no other instance of `tethernet-cli` or `com.tethernet.helper` is already running against the device.

## Permissions and the privileged helper

### `Tethernet needs root to create the feth virtual interface and open /dev/bpf*.`

Run `tethernet-cli` with `sudo`:

```bash
sudo tethernet-cli
```

Device discovery works without root via `tethernet-cli --list`.

### Helper install, mismatch, or uninstall issues in the GUI

* **No `./gui/Scripts/` directory in terminal.** If you installed `Tethernet.app` via Homebrew or a release archive, run the scripts embedded inside the app bundle:

  ```bash
  # Homebrew installation
  sudo "$(brew --prefix)/opt/tethernet/Tethernet.app/Contents/Library/HelperTools/install-helper.sh"

  # App copied into /Applications
  sudo /Applications/Tethernet.app/Contents/Library/HelperTools/install-helper.sh
  ```

  Replace `install-helper.sh` with `uninstall-helper.sh` to unregister the LaunchDaemon and remove `/Library/PrivilegedHelperTools/com.tethernet.helper`.

* **Helper remains installed after `brew uninstall tethernet`.** Click **Uninstall the helper…** on the **Manage** page, or run `uninstall-helper.sh`, before uninstalling the formula.

* **`The privileged helper needs updating` or a version mismatch appears on the Manage page.** `brew upgrade tethernet` replaces `Tethernet.app` but cannot update `/Library/PrivilegedHelperTools`. Click **Update the helper** in the app, or run `install-helper.sh` again from the upgraded app bundle.

* **App keeps showing `The privileged helper must be installed`.** Inspect the LaunchDaemon registration and helper log:

  ```bash
  launchctl print system/com.tethernet.helper
  cat /var/log/tethernet-helper.log
  ```

* **`This copy of Tethernet carries no installer payload`.** You launched the bare SwiftPM executable via `swift run` instead of the packaged `.app`. Open `dist/Tethernet.app`, or install the helper with `sudo ./gui/Scripts/install-helper.sh` after building the GUI target.

### Gatekeeper blocks a downloaded binary

Prebuilt binaries from GitHub Releases are unsigned and receive macOS quarantine attributes when downloaded by a browser. Remove the quarantine attribute before running:

```bash
xattr -d com.apple.quarantine tethernet-cli
xattr -dr com.apple.quarantine Tethernet.app
```

Homebrew installations and local source builds carry no quarantine attribute.

## Kernel sysctl errors

### `sysctl net.link.fake.<name> is currently 1 but must be 0`

Tethernet checks six `if_fake` sysctls before creating `feth` interfaces: `hwcsum`, `fcs`, `tso_support`, `lro`, `trailer_length`, and `separate_frame_header`. macOS snapshots those flags into the interface when `feth` is created, so changing them afterward has no effect.

Run the `sudo sysctl -w` command shown in the GUI warning card or CLI error output before connecting, for example:

```bash
sudo sysctl -w net.link.fake.hwcsum=0
```

## DHCP, routing, and DNS

### `DHCP did not obtain a lease within 10 seconds`

* Confirm that USB tethering is enabled on the device.
* Open the **Throughput** page in the GUI, or run the CLI with `--stats 1000`, to check whether frames leave and return.
* If the connected device runs no DHCP server, switch to **Static IP** on the **Network** page or configure an address manually with `ifconfig`.

### Interface has an IP address, but traffic does not reach the internet

Another network interface, such as Wi-Fi, Ethernet, or a VPN, still holds the primary default route.

* **In the GUI.** Open the **Network** page, turn on **Route all traffic through this interface**, and click **Apply**.
* **In the CLI.** Point the global default route at the router learned over DHCP. Replace `feth0` with the interface name printed by `tethernet-cli`:

  ```bash
  sudo route -n change default "$(ipconfig getoption feth0 router)"
  ```

  If no global default route exists yet, run `add` instead of `change`.

### Static IP DNS settings do not resolve hostnames

macOS `IPConfiguration` publishes DNS servers automatically only in DHCP mode. In **Static IP** mode, Tethernet writes your DNS servers to the dynamic store on a best-effort basis and shows the active resolver read back from macOS under **Currently effective**. Check that read-back block after clicking **Apply** to see whether macOS adopted your DNS servers.

### Virtual interface disappears after a reboot or network change

`ipconfig set` creates a temporary service outside System Settings that lasts only until the next network configuration change or reboot. This is how macOS handles `feth` virtual interfaces. Reopen `Tethernet.app`, or restart `tethernet-cli` and `ipconfig`, after rebooting.

## Throughput lower than expected

Inspect the startup lines in the **Log** page or `tethernet-cli` output:

* `device aggregation limit ... / 1 packets` means the device sends one Ethernet frame per USB transfer instead of aggregating frames.
* `link batch write unavailable (writing one frame at a time)` means the host runs macOS 13 or earlier without `BIOCSBATCHWRITE`.

Use the diagnostic table in [PERFORMANCE.md](PERFORMANCE.md) to match `--stats` counters against bottlenecks.

## Frequently asked questions

### Does Android USB tethering work on macOS without extra software?

No. macOS ships no built-in RNDIS driver, so plugging in an Android phone in USB tethering mode creates no network interface. Tethernet provides that driver in user space.

### Do I need to disable SIP or lower security settings on Apple Silicon?

No. Those requirements apply only to kernel extensions. Tethernet runs in user space and loads no kernel code. Its background helper asks for an administrator password once during installation and when performing privileged actions.

### HoRNDIS shows "Disabled Software" with no Allow button. Can I fix it?

That message means macOS is blocking a third-party kernel extension, which the kext cannot override. Loading a kext on Apple Silicon requires booting into macOS Recovery and lowering the security policy. Tethernet replaces HoRNDIS without using a kernel extension:

| Property | HoRNDIS | Tethernet |
| --- | --- | --- |
| Software model | Kernel extension | User-space program |
| Apple Silicon | Requires Reduced Security in Recovery and a reboot | Runs under Full Security as an ordinary app |
| SIP | Often requires weakening SIP | Leaves SIP enabled |
| macOS upgrades | May stop loading until re-approved or rebuilt | Keeps working with no kext to re-approve |
| Worst-case fault | Kernel panic | Process exits |
| Upstream status | Latest release `9.2` is from August 2018; ["MacOS Sonoma not supported"](https://github.com/jwise/HoRNDIS/issues/169) remains open | Maintained |

### Does Tethernet work on Apple Silicon and Intel Macs?

Yes. Both architectures run the same code path. Note that GitHub Releases assets target `arm64` only, so Intel users should install via Homebrew or build from source.

### Which devices are supported?

Any device exposing a standard or Android-quirk RNDIS interface works, including Android phones in USB tethering mode, Windows Phones, and Linux `g_ether` or `u_ether` USB gadgets such as Raspberry Pi Zero and BeagleBone. Run `tethernet-cli --list` without root to verify detection.

### Do I need Tethernet for iPhone USB tethering?

No. macOS supports iPhone USB tethering out of the box.
