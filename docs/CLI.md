# Command-line tool

`tethernet-cli` creates the `feth` virtual interface pair, bridges Ethernet frames between USB and BPF, and tears down both sides when you stop it. Unlike the graphical app, the CLI does not assign IP addresses or routes, so you configure the interface separately with macOS networking tools.

## Quick start

These commands assume `tethernet-cli` is on your `PATH`. If you built from source, run `./build/bin/tethernet-cli` instead.

1. Check whether macOS detects your device without `sudo`:

   ```bash
   tethernet-cli --list
   ```

2. Start the driver:

   ```bash
   sudo tethernet-cli
   ```

   On startup, `tethernet-cli` prints the name of the system-side virtual interface it created, usually `feth0`, along with follow-up configuration commands.

3. In another terminal, request a DHCP lease using that interface name:

   ```bash
   sudo ipconfig set feth0 DHCP
   ipconfig getifaddr feth0
   ipconfig getsummary feth0
   ```

4. If your Mac remains connected to Wi-Fi or Ethernet and you want traffic to go over the phone, point the global default route at it:

   ```bash
   sudo route -n change default "$(ipconfig getoption feth0 router)"
   ```

   This replaces the existing default route. If your Mac has no other active network interface, macOS selects `feth0` on its own and you can skip this step.

Press `Ctrl-C` in the terminal running `tethernet-cli` to stop. The driver sends an RNDIS halt message to the device and destroys the virtual interface pair before exiting.

## Why root is required

| Operation | Root required | Reason |
| --- | --- | --- |
| Create or destroy `feth` | Yes | The kernel enforces `proc_suser` on `SIOCIFCREATE` and `SIOCSDRVSPEC`. |
| Open `/dev/bpf*` | Yes | BPF device nodes use `0600 root:wheel` permissions, and macOS has no `access_bpf` group like FreeBSD. |
| Claim the RNDIS interface via `libusb` | No | macOS ships no RNDIS kernel driver, so nothing else holds the interface. A non-sandboxed CLI needs neither root nor entitlements. |

Because USB access needs no extra privileges, `tethernet-cli --list` works without `sudo`.

## Command-line options

### Device selection

| Option | Default | Description |
| --- | --- | --- |
| `--list` | Off | List detected RNDIS devices and exit without root. |
| `--vid <hex>` | Unset | Match only the given USB vendor ID in hex, such as `18d1`. |
| `--pid <hex>` | Unset | Match only the given USB product ID in hex, such as `4ee4`. |

### Interface settings

| Option | Default | Description |
| --- | --- | --- |
| `--mtu <bytes>` | `1500` | Desired MTU. Lowered automatically if the device reports a smaller limit, and capped by `sysctl net.link.fake.max_mtu`. |
| `--keep-feth-mac` | Off | Keep the kernel-assigned MAC on the system-side `feth` interface instead of adopting the device MAC. Use this only when debugging MAC address conflicts. |

### Performance tuning

See [PERFORMANCE.md](PERFORMANCE.md) for how these parameters affect throughput and bottleneck behavior.

| Option | Default | Description |
| --- | --- | --- |
| `--rx-transfers <n>` | `16` | Number of concurrent bulk IN transfers in flight. |
| `--tx-transfers <n>` | `4` | Number of concurrent bulk OUT transfers in flight. |
| `--rx-transfer-kb <n>` | `16` | Buffer size in KiB per bulk IN transfer. |
| `--max-transfer-kb <n>` | `16` | `MaxTransferSize` advertised in `INITIALIZE_MSG` in KiB. Controls how much multi-packet aggregation the device can perform. |
| `--max-tx-packets <n>` | `0` | Maximum RNDIS packets packed into one host-to-device transfer. Setting `0` honors the device-reported `MaxPacketsPerMessage`. Diagnostic use only. |
| `--bpf-buffer-kb <n>` | `4096` | Requested BPF kernel capture buffer size in KiB. |

### Logging, language, and help

| Option | Default | Description |
| --- | --- | --- |
| `--stats <ms>` | `5000` | Print throughput and drop counters every `<ms>` milliseconds. Setting `0` disables periodic output. |
| `--log <level>` | `info` | Log verbosity. Accepted values are `trace`, `debug`, `info`, `warn`, `error`, and `off`. |
| `--no-color` | Off | Disable ANSI colors in log output. |
| `--lang <language>` | `auto` | Interface language. Accepted values are `en`, `english`, `auto`, and `system`. |
| `-h`, `--help` | Off | Show usage help and exit. |
| `-V`, `--version` | Off | Show version and build information and exit. |

## Reading statistics output

Running with `--stats 1000` prints one summary line every second:

```text
RX     3421 pps /    41.43 Mbps (dropped 0)  |  TX     1180 pps /    14.29 Mbps (dropped 0)  |  queue depth 0  kernel drops 0  backpressure 0
```

| Field | Meaning |
| --- | --- |
| `RX ... (dropped N)` | Frames and throughput delivered from USB to `feth`. Drops happen when the lock-free `FrameRing` queue fills faster than the injector thread writes to BPF. |
| `TX ... (dropped N)` | Frames and throughput sent from `feth` to USB. Drops occur when frames arrive oversized or while the RNDIS link is down. |
| `queue depth` | Current frames queued inside the RX `FrameRing` waiting for BPF write. |
| `kernel drops` | Cumulative drops reported by the kernel BPF buffer through `BIOCGSTATS`. |
| `backpressure` | Cumulative waits because all bulk OUT transfer slots were busy when transmitting. |

## Language and environment variables

When `--lang` is `auto` or omitted, `tethernet-cli` reads `TETHERNET_LANG`, `LC_ALL`, `LC_MESSAGES`, and `LANG` in that order and takes the first non-empty value. English is the only shipped language today, so `en` and `auto` both select English and any other value exits with an error:

```bash
tethernet-cli --lang en --help
TETHERNET_LANG=en tethernet-cli --list
```

Whether `sudo` preserves `LANG` depends on your `sudoers` `env_keep` setting. Pass `--lang` explicitly under `sudo` if you want a known setting checked at startup.
