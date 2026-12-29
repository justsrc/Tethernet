# Performance tuning guide

Architectural background is in [DESIGN.md](DESIGN.md). This guide covers throughput ceilings, tuning flags, and bottleneck diagnostics.

## Core constraint

On macOS, system calls cost far more than copying Ethernet frames or moving pointers through lock-free rings. Every tuning parameter works by amortizing system calls and USB round trips across larger batches of frames.

## Theoretical throughput ceiling

| USB link speed | Theoretical RNDIS payload ceiling | Full-frame rate at 1514 bytes |
| --- | --- | --- |
| USB 2.0 full-speed | About 12 Mbps | About 1,000 pps |
| USB 2.0 high-speed | About 426 Mbps | About 35,000 pps |
| USB 3.0 SuperSpeed | About 4 Gbps | About 330,000 pps |

For USB 2.0 high-speed, `wMaxPacketSize=512` allows up to 13 bulk data packets per 125-microsecond microframe. That gives `6656 bytes / 125 us = 53.248 MB/s`, or roughly 426 Mbps before USB and RNDIS framing overhead.

The lock-free `FrameRing` handoff has orders of magnitude more capacity than USB links, so bottlenecks sit on the USB bus, device firmware, or syscall layer rather than queue code.

## Tuning flags

### `--max-transfer-kb`

Default is `16`. Controls the `MaxTransferSize` advertised in `INITIALIZE_MSG`. This is the primary knob for downstream RX speed because it is the only signal that tells the USB device it may aggregate multiple `PACKET_MSG` frames into one bulk IN transfer.

* Linux `rndis_host` advertises `2048` bytes, which allows only one full frame per transfer. Tethernet defaults to `16` KiB and stays within the `0x4000` ceiling specified for USB 1.1 devices.
* The bulk IN buffer sizes expand automatically to match this value, so in-flight memory equals `rx_transfers * max_transfer_kb`, or `256 KiB` at defaults.
* Mainline Linux `g_ether` gadgets still report `MaxPacketsPerMessage = 1` and send one frame per transfer regardless of this setting, while patched Android kernels can aggregate multiple packets per transfer. Check `device aggregation limit` in the startup log to confirm what the phone negotiated.

### `--rx-transfers` and `--rx-transfer-kb`

Defaults are `16` transfers of `16 KiB`. That keeps `256 KiB` in flight so user-space callback scheduling jitter does not starve the USB host controller queue.

Avoid using many tiny transfers. On macOS, every `libusb_submit_transfer` incurs multiple IOKit user-client calls, including `darwin_get_pipe_properties` before submission. Larger, fewer transfers minimize IOKit overhead without hitting Linux's 16 KiB URB split limit, because Darwin imposes no 16 KiB bulk transfer split.

### `--bpf-buffer-kb`

Default is `4096`. Sets the kernel BPF capture buffer size. Because Darwin BPF double-buffers store and hold regions, actual wired kernel memory is twice this request.

macOS clamps requests exceeding `sysctl debug.bpf_bufsize_cap`, 32 MiB on recent releases, without failing and writes the effective size back into the `BIOCSBLEN` argument. Tethernet logs an informational message when clamped. Enlarging the buffer beyond 4 MiB adds memory cost without shrinking the double-buffer copy window.

### `--mtu`

Default is `1500`. Capped by `sysctl net.link.fake.max_mtu`, typically `2048`, which macOS snapshots at `feth` creation time. With `BIOCSHDRCMPLT=1`, Darwin `bpfwrite` enforces `frame_bytes <= mtu + 18`. Tethernet automatically lowers the negotiated MTU if the device reports a smaller `MaxTransferSize` or `OID_GEN_MAXIMUM_FRAME_SIZE`.

### Build flags

Build with `RelWithDebInfo` or `Release` and disable all sanitizers before benchmarking:

```bash
cmake -S . -B build-rel -DCMAKE_BUILD_TYPE=Release
cmake --build build-rel -j
```

* Avoid forcing `-O3`. Memory copies and system calls dominate runtime, so aggressive loop unrolling enlarges code without helping I/O paths.
* `-DTETHERNET_NATIVE_ARCH=ON` passes `-mcpu=native` and produces binaries tied to the host CPU generation while adding little benefit, because baseline Apple Silicon targets already emit LSE atomics and NEON instructions.

## Diagnosing bottlenecks

Run `tethernet-cli --stats 1000` to print one counters line per second:

```text
RX     3421 pps /   41.43 Mbps (dropped 0)  |  TX     1180 pps /   14.29 Mbps (dropped 0)  |  queue depth 0  kernel drops 0  backpressure 0
```

| Symptom | Meaning | Adjustment |
| --- | --- | --- |
| `queue depth` remains near capacity | The RX injector thread cannot write to BPF as fast as USB receives frames | Check that the startup log says `link batch write available`; adjust `BridgeConfig::rx_write_batch` in source if needed |
| `RX dropped` increases | The RX `FrameRing` filled up | Same cause as above; check `link batch write` status or increase `BridgeConfig::rx_ring_frames` in source |
| `kernel drops` increases | The kernel BPF buffer overflowed before `tx-extract` drained it | Increase `--bpf-buffer-kb` or reduce background CPU contention |
| `backpressure` increases alongside low TX | All bulk OUT slots were busy when transmitting | Check whether the USB device itself is saturated, or raise `--tx-transfers` |
| `TX dropped` rises while `backpressure` stays `0` | The bridge rejected oversized frames or received them while the RNDIS link was down | Check negotiated MTU and link status messages |
| Both RX and TX stay low with zero drops | The device firmware, USB link speed, or peer connection limits throughput | Inspect `device aggregation limit` and link speed in the startup logs |

Check these two startup log lines to verify aggregation and batching:

```text
data channel ready: RX 16 x 16 KiB (256 KiB in flight), TX 4 x 16 KiB; device aggregation limit 1580 bytes / 1 packets, alignment 1 bytes
data path started: RX queue 2048 frames (4352 KiB), RX write batch 64 frames, TX submit batch 256 frames, link batch write available
```

* `device aggregation limit ... / 1 packets` shows the device sends one frame per USB transfer, so raising `--max-transfer-kb` has no effect.
* `link batch write unavailable (writing one frame at a time)` shows the host lacks `BIOCSBATCHWRITE` on macOS 13 or earlier, so RX pays one syscall per frame.

## Known platform limits

| Limitation | Impact | Workaround |
| --- | --- | --- |
| Darwin BPF lacks zero-copy via `BIOCSETZBUF` | One kernel-to-user copy per direction | None; FreeBSD supports zero-copy BPF, Darwin does not |
| macOS has no core-pinning API | Data-path threads rely on QoS scheduling and can migrate across performance and efficiency cores | None beyond `USER_INTERACTIVE` QoS |
| `libusb_dev_mem_alloc` returns `NULL` on Darwin | No zero-copy USB DMA buffers | Tethernet uses `posix_memalign` aligned to `hw.pagesize`, `16384` on Apple Silicon, to minimize IOKit DMA scatter-gather descriptors |
| `libusb` control transfers are slow on Apple Silicon | Keep-alives and OID queries cost milliseconds | Never run control requests on the data hot path or reduce `StateMachineConfig::keepalive_interval_millis` below 5 seconds |
| `BIOCSBATCHWRITE` requires macOS 14 or later | macOS 13 and earlier fall back to one write syscall per frame | Automatic fallback |
| Community reports of `feth` kernel `mbuf` panics above roughly 5 to 8 Gbps | Minimal risk over USB RNDIS | USB 2.0 high-speed caps well under 426 Mbps and USB RNDIS rarely approaches multi-gigabit rates |
| Backpressure on TX bulk OUT pool | Earlier builds discarded batch remainders immediately when the pool filled | Fixed in `Bridge::RunTransmitExtractor`, which waits up to 50 ms via `WaitForSendCapacity` for a free transfer slot instead of dropping |
| Bidirectional RTT inflation under saturated RX | Concurrent heavy RX traffic queues frames and can raise round-trip latency for TX ACKs | Lowering RX queue capacity reduces latency at the cost of peak burst absorption |
