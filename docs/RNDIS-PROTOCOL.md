# RNDIS protocol reference

This reference documents the wire-format constants and state transitions used to implement host-side RNDIS. Every value matches [protocol.h](../include/tethernet/rndis/protocol.h) and was cross-checked against Linux kernel sources `drivers/net/usb/rndis_host.c`, `include/linux/usb/rndis_host.h`, and `drivers/usb/gadget/function/rndis.c`.

## 0. Three rules that are easiest to get wrong

### Multi-byte fields are little-endian

RNDIS originates from Windows NDIS. Do not overlay wire buffers with packed C structs, because RNDIS messages inside bulk transfers are only 4-byte aligned and encapsulated Ethernet payloads start at whatever `DataOffset` specifies. Tethernet decodes and encodes every integer field explicitly with `memcpy` and the `LoadLe32` and `StoreLe32` byte-order helpers, which Clang compiles down to single load instructions.

### Offset fields use message start plus 8 as their base

`DataOffset`, `OOBDataOffset`, and `PerPacketInfoOffset` in `REMOTE_NDIS_PACKET_MSG`, along with `InformationBufferOffset` in `QUERY`, `SET`, and `QUERY_CMPLT`, count bytes relative to offset 8 of the message rather than offset 0:

```text
absolute offset = 8 + field value
```

When an Ethernet frame immediately follows a 44-byte `PACKET_MSG` header, `DataOffset` must be `36`, not `44`. A `static_assert` in `protocol.h` enforces `kPacketInlineDataOffset == 36`.

### `INDICATE_STATUS` `StatusBufferOffset` is the exception

Microsoft documentation defines `StatusBufferOffset` relative to message start `+0` rather than `+8`, which contradicts the rule above. Most status notifications, such as `MEDIA_CONNECT` and `MEDIA_DISCONNECT`, carry a zero-length status buffer. When `StatusBufferLength` is non-zero, Tethernet checks `+8` bounds first, falls back to `+0`, and drops only the optional status buffer while still honoring `Status` if both bounds fail.

## 1. Message type codes

| Message | Code | Notes |
| --- | --- | --- |
| `REMOTE_NDIS_PACKET_MSG` | `0x00000001` | Data-plane Ethernet frame wrapper |
| `REMOTE_NDIS_INITIALIZE_MSG` | `0x00000002` | Host initialization request |
| `REMOTE_NDIS_HALT_MSG` | `0x00000003` | Host halt command; the device sends no reply |
| `REMOTE_NDIS_QUERY_MSG` | `0x00000004` | Query an OID |
| `REMOTE_NDIS_SET_MSG` | `0x00000005` | Set an OID |
| `REMOTE_NDIS_RESET_MSG` | `0x00000006` | Soft reset; has no `RequestId` |
| `REMOTE_NDIS_INDICATE_STATUS_MSG` | `0x00000007` | Device-initiated notification; no `RequestId` and no reply |
| `REMOTE_NDIS_KEEPALIVE_MSG` | `0x00000008` | Initiated by either host or device |
| Completion message | `request \| 0x80000000` | Sets the high bit of the request code |
| `RNDIS_MSG_BUS` | `0xFF000001` | Vendor bus message; recognized and ignored |

Connection-oriented CONDIS messages from `0x00008001` to `0x00008007` do not apply to 802.3 Ethernet devices. Tethernet recognizes them only to report an explicit unsupported error instead of an unknown message code.

## 2. Message lengths and field offsets

All header fields are 32-bit little-endian integers.

| Message | Total bytes | Field offsets |
| --- | --- | --- |
| `INITIALIZE_MSG` | 24 | Type@0, Length@4, RequestId@8, MajorVersion@12, MinorVersion@16, MaxTransferSize@20 |
| `INITIALIZE_CMPLT` | 52 | Type@0, Length@4, RequestId@8, Status@12, MajorVersion@16, MinorVersion@20, DeviceFlags@24, Medium@28, MaxPacketsPerMessage@32, MaxTransferSize@36, PacketAlignmentFactor@40, AFListOffset@44, AFListSize@48 |
| `HALT_MSG` | 12 | Type@0, Length@4, RequestId@8 |
| `QUERY_MSG` and `SET_MSG` | 28 plus payload | Type@0, Length@4, RequestId@8, Oid@12, InfoBufferLength@16, InfoBufferOffset@20, DeviceVcHandle@24 |
| `QUERY_CMPLT` | 24 plus payload | Type@0, Length@4, RequestId@8, Status@12, InfoBufferLength@16, InfoBufferOffset@20 |
| `SET_CMPLT` | 16 | Type@0, Length@4, RequestId@8, Status@12 |
| `RESET_MSG` | 12 | Type@0, Length@4, Reserved@8 |
| `RESET_CMPLT` | 16 | Type@0, Length@4, Status@8, AddressingReset@12 |
| `INDICATE_STATUS_MSG` | 20 plus payload | Type@0, Length@4, Status@8, StatusBufferLength@12, StatusBufferOffset@16 |
| `KEEPALIVE_MSG` | 12 | Type@0, Length@4, RequestId@8 |
| `KEEPALIVE_CMPLT` | 16 | Type@0, Length@4, RequestId@8, Status@12 |
| `PACKET_MSG` header | 44 | Type@0, Length@4, DataOffset@8, DataLength@12, OOBDataOffset@16, OOBDataLength@20, NumOOBDataElements@24, PerPacketInfoOffset@28, PerPacketInfoLength@32, VcHandle@36, Reserved@40 |

Notice that `RESET_MSG` places `Reserved` at offset 8 instead of `RequestId`, and `RESET_CMPLT` places `Status` at offset 8 instead of 12.

When the data payload immediately follows the header, offset fields take these values:

| Message | Header bytes | Inline offset value |
| --- | --- | --- |
| `PACKET_MSG` | 44 | 36 |
| `QUERY_MSG` and `SET_MSG` | 28 | 20 |
| `QUERY_CMPLT` | 24 | 16 |

## 3. Status codes

Key status codes from `StatusCode` in `protocol.h`:

| Name | Value | Meaning |
| --- | --- | --- |
| `SUCCESS` | `0x00000000` | Operation succeeded |
| `PENDING` | `0x00000103` | Operation pending |
| `MEDIA_CONNECT` | `0x4001000B` | Link up |
| `MEDIA_DISCONNECT` | `0x4001000C` | Link down |
| `LINK_SPEED_CHANGE` | `0x40010013` | Link speed updated |
| `FAILURE` | `0xC0000001` | Generic failure |
| `NOT_SUPPORTED` | `0xC00000BB` | Normal response for unsupported optional OIDs |
| `INVALID_LENGTH` | `0xC0010014` | Buffer length invalid |
| `INVALID_DATA` | `0xC0010015` | Invalid payload data |
| `BUFFER_TOO_SHORT` | `0xC0010016` | Response buffer too short |
| `INVALID_OID` | `0xC0010017` | Unknown or unsupported OID |

Status codes satisfy failure when `(status & 0xC0000000) == 0xC0000000`. All symbolic names live solely in `StatusName` inside `src/rndis/protocol.cc`.

## 4. Object identifiers

| OID | Value | Format | Role in Tethernet |
| --- | --- | --- | --- |
| `OID_GEN_SUPPORTED_LIST` | `0x00010101` | Variable-length LE32 array | Unused |
| `OID_GEN_MAXIMUM_FRAME_SIZE` | `0x00010106` | LE32 excluding 14-byte Ethernet header | Validated and can lower negotiated MTU |
| `OID_GEN_LINK_SPEED` | `0x00010107` | LE32 in units of 100 bps | Logged and shown in status |
| `OID_GEN_VENDOR_ID` | `0x0001010C` | LE32; low 24 bits hold OUI | Logged |
| `OID_GEN_VENDOR_DESCRIPTION` | `0x0001010D` | Variable-length ASCII, not always NUL-terminated | Logged and shown in status |
| `OID_GEN_CURRENT_PACKET_FILTER` | `0x0001010E` | LE32 bitmask | Data flows only after setting a non-zero mask |
| `OID_GEN_MEDIA_CONNECT_STATUS` | `0x00010114` | LE32 where `0` means connected and `1` means disconnected | Initial link state |
| `OID_GEN_PHYSICAL_MEDIUM` | `0x00010202` | Optional LE32 | Logged; failure is non-fatal |
| `OID_802_3_PERMANENT_ADDRESS` | `0x01010101` | 6-byte MAC | Adopted by system-side `feth` |
| `OID_802_3_CURRENT_ADDRESS` | `0x01010102` | 6-byte MAC | Logged |
| `OID_802_3_MULTICAST_LIST` | `0x01010103` | 6N bytes on `SET` | Unused because `ALL_MULTICAST` is set |

In `OID_GEN_MEDIA_CONNECT_STATUS`, `0` means connected, not disconnected. Avoid querying `OID_802_3_MULTICAST_LIST`, because Linux gadgets can return a 4-byte `0xE0000000` instead of a 6-byte MAC list.

### Undocumented `InformationBufferLength` rule on `QUERY_MSG`

Observed from Windows ActiveSync 4.1 driver captures:

| Query return shape | Required `InformationBufferLength` | Consequence of mismatch |
| --- | --- | --- |
| Fixed-length response | Must be at least the expected response byte length, with zero-padded request tail | Device returns `RNDIS_STATUS_INVALID_LENGTH` |
| Variable-length response | Must be `0` | Device returns `RNDIS_STATUS_INVALID_LENGTH` |

`Encode(QueryRequest)` inspects `IsVariableLengthOid()` automatically so callers do not manage this distinction manually.

## 5. Packet filter bitmask

| Bitmask flag | Value |
| --- | --- |
| `DIRECTED` | `0x00000001` |
| `MULTICAST` | `0x00000002` |
| `ALL_MULTICAST` | `0x00000004` |
| `BROADCAST` | `0x00000008` |
| `PROMISCUOUS` | `0x00000020` |

Tethernet sets `DIRECTED | BROADCAST | ALL_MULTICAST | PROMISCUOUS`, `0x0000002D`, which matches Linux `rndis_host`. Enabling `PROMISCUOUS` lets frames with arbitrary MAC addresses cross the virtual Ethernet bridge, and `ALL_MULTICAST` passes IPv6 neighbor discovery traffic without maintaining a multicast address list.

## 6. Host-side state machine

The host mirrors the three specification device states and adds transitional states:

```text
kUninitialized --Start() / INITIALIZE--> kInitializing --CMPLT + negotiated--> kInitialized
      ^                                       |                                     |
      |                               negotiation failed                   SET filter != 0
      |                                       |                                     v
      +-------------- HALT / disconnect ------+-------------------------- kDataInitialized
                                                                                    |
                                                                       SET filter=0 | Stop()
                                                                                    v
                                                                               kHalting
```

State transitions defined by the specification:

* Bus attachment places the device in uninitialized state.
* `INITIALIZE_MSG` followed by `INITIALIZE_CMPLT` with `SUCCESS` moves the device to initialized state.
* `SET` on `OID_GEN_CURRENT_PACKET_FILTER` with a non-zero mask enters data-initialized state, where packet forwarding begins.
* `SET` with filter `0` returns the device to initialized state.
* `HALT_MSG` or USB disconnect returns immediately to uninitialized state.

### Startup sequence

Modeled on Linux `generic_rndis_bind`:

| Step | Operation | Fatal on failure |
| --- | --- | --- |
| 1 | `INITIALIZE_MSG` and `INITIALIZE_CMPLT` parameter negotiation | Yes |
| 2 | `QUERY OID_GEN_PHYSICAL_MEDIUM` with length 4 | No |
| 3 | `QUERY OID_802_3_PERMANENT_ADDRESS` with length 48 | Yes |
| 4 | `QUERY` current MAC, max frame size, link speed, media status, and vendor description | No |
| 5 | `SET OID_GEN_CURRENT_PACKET_FILTER = 0x2D` | Yes |

Any fatal failure transmits `HALT_MSG` before returning the error so the device does not remain wedged in an intermediate state.

### Three control-channel hazards

1. **Serialize control requests.** `GET_ENCAPSULATED_RESPONSE` pops the next queued control response without selecting by `RequestId`, so only one control request may run at a time.
2. **Dispatch unsolicited messages while waiting.** A device can emit `INDICATE_STATUS_MSG` or a device-initiated `KEEPALIVE_MSG` before sending the `*_CMPLT` for a pending command. The host must reply to device keep-alives with `KEEPALIVE_CMPLT` and dispatch incoming messages by `MessageType` instead of assuming the next read matches the current request.
3. **Replay addressing after `RESET`.** A soft reset drops all queued requests and packets. When `RESET_CMPLT` sets `AddressingReset` to a non-zero value, the host must resend `SET` for `OID_GEN_CURRENT_PACKET_FILTER` before data resumes. Mainline Linux gadgets set `AddressingReset` to `1` unconditionally.

## 7. USB transport layer

### Control channel requests

| Request | `bmRequestType` | `bRequest` | `wValue` | `wIndex` |
| --- | --- | --- | --- | --- |
| `SEND_ENCAPSULATED_COMMAND` | `0x21` | `0x00` | `0` | Communication interface number |
| `GET_ENCAPSULATED_RESPONSE` | `0xA1` | `0x01` | `0` | Communication interface number |

When no response is ready yet, RNDIS requires the device to answer `GET_ENCAPSULATED_RESPONSE` with a single `0x00` byte rather than stalling EP0. Responses shorter than 8 bytes mean "not ready yet, retry" rather than a protocol error.

### Interrupt IN notifications

RNDIS interrupt notifications carry 8 bytes as two little-endian 32-bit integers, `Notification` at offset 0, `0x00000001` for `RESPONSE_AVAILABLE`, and `Reserved` at offset 4. This differs from CDC `usb_cdc_notification`.

Devices follow three notification behaviors:

1. Spec-compliant devices send `RESPONSE_AVAILABLE` on interrupt IN before answering on EP0.
2. Some gadgets ignore interrupt IN and expect the host to poll `GET_ENCAPSULATED_RESPONSE`, up to 10 attempts spaced 40 ms apart in Linux.
3. Some devices refuse EP0 control reads until interrupt IN has been read at least once.

When an interrupt IN endpoint exists, Tethernet waits once for an asynchronous notification without treating timeouts as errors, then polls EP0.

### Interface signatures

| Device class | Communication interface | Data interface |
| --- | --- | --- |
| Standard Microsoft RNDIS | `0x02 / 0x02 / 0xFF` | `0x0A / 0x00 / 0x00` |
| ActiveSync / Windows Mobile | `0xEF / 0x01 / 0x01` | `0x0A / 0x00 / 0x00` |
| Wireless RNDIS for Android tethering and WWAN | `0xE0 / 0x01 / 0x03` | `0x0A / 0x00 / 0x00` |
| Novatel / Verizon USB730L variant | `0xEF / 0x04 / 0x01` | `0x0A / 0x00 / 0x00` |

Tethernet skips interfaces with class `0x02` and non-zero CDC ACM `bmCapabilities`, because those belong to standard `cdc-acm` modems. This check must apply only to class `0x02` because wireless-class `0xE0` RNDIS functions repurpose that descriptor byte.

## 8. Multi-packet aggregation and ZLP avoidance

### Aggregation rules

* Device-to-host aggregated `PACKET_MSG` records align to 8-byte boundaries relative to the start of the transfer.
* Host-to-device aggregated records obey the `PacketAlignmentFactor` returned in `INITIALIZE_CMPLT`. Tethernet computes alignment as `1 << factor` and clamps the factor at `7` for a 128-byte ceiling.
* Every `PACKET_MSG` except the final one includes trailing alignment padding inside its `MessageLength`. The final message excludes outer padding.
* A single bulk transfer cannot exceed the peer's `MaxTransferSize` or `MaxPacketsPerMessage`.
* Parsers advance across records with `offset += MessageLength`.

Tethernet appends padding retroactively to the preceding record's `MessageLength` only when packing a subsequent frame. The final record keeps an exact `MessageLength` of `44 + frame_length`.

### Avoiding zero-length packets

RNDIS forbids the host from sending USB zero-length packets. When a bulk OUT payload ends on an exact multiple of `wMaxPacketSize`, Tethernet appends one `0x00` byte so the USB host controller issues a short packet. That trailing byte sits past the final `MessageLength`.

Symmetrically, the RX decoder accepts transfers where `actual_length > MessageLength` and ignores trailing tails shorter than the 44-byte `PACKET_MSG` header. `LIBUSB_TRANSFER_ADD_ZERO_PACKET` is Linux-only and unsupported by `libusb` on macOS.

## 9. `MaxTransferSize` and RX aggregation

`MaxTransferSize` advertised by the host in `INITIALIZE_MSG` is the primary control that allows a device to pack multiple `PACKET_MSG` records into one bulk IN transfer. While Linux advertises 2048 bytes on high-speed USB, Tethernet advertises `16 KiB` by default, tunable via `--max-transfer-kb`, within the `0x4000` ceiling documented for USB 1.1 devices. Bulk IN buffers automatically grow to at least this size so aggregated transfers never truncate.

## 10. Known device quirks

| Quirk | Symptom | Handling |
| --- | --- | --- |
| Broken Android CDC Union descriptor | Missing functional descriptor or invalid interface index | Falls back to assuming interface `0` is control and interface `1` is data, matching Linux `android_rndis_quirk` |
| `MaxPacketsPerMessage = 0` | Device reports zero packet limit | Treated as `1` |
| Qualcomm aggregation patch | `MaxPacketsPerMessage` defaults to 3 or higher | Honored up to the device limit unless capped by `--max-tx-packets` |
| `PacketAlignmentFactor > 7` | Illegal shift exponent | Clamped to `7` |
| Tiny `MaxTransferSize` | HTC Diamond devices report `1536`, below `1558` for a 1500-byte frame | Lowers negotiated MTU to `1536 - 58 = 1478` |
| Huge `MaxTransferSize` | Some Windows Mobile devices report 8 KiB or 16 KiB frame limits | Clamped to host buffer bounds |
| Mainline Linux `g_ether` gadget | `MaxPacketsPerMessage = 1`, `MaxTransferSize = 1580`, alignment `0`, `CONNECTIONLESS`, `802_3` | Used as the unit-test baseline |

## 11. Timeout constants

| Constant | Spec value | Tethernet value | Rationale |
| --- | --- | --- | --- |
| `ControlTimeoutPeriod` | 10 seconds | 5 seconds | Matches Linux; devices needing 10 seconds for a single control response are already unusable |
| `KeepAliveTimeoutPeriod` | 5 seconds | 5 seconds | Triggers only when no device message has arrived for 5 seconds |
| Control buffer | At least 1024 bytes | 1536 bytes | Leaves headroom above Windows `1025`-byte queries |

Because `libusb` control transfers are slower on Apple Silicon than on x86_64, avoid reducing keep-alive intervals aggressively.
