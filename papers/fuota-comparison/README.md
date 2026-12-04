# FUOTA protocol comparison

Every FUOTA protocol in this repository on one and the same deployment: the same node
positions, firmware size, channel and energy model. It answers what one firmware update costs a
device under each protocol, and how long it takes to update the fleet.

## Running

From the repository root:

```bash
pipenv run python papers/fuota-comparison/main.py --nodes 10 --radius 400 --firmware-kb 100
```

Other options: `--exponent`, `--shadowing`, `--sensitivity`, `--loss`, `--duty-cycle`,
`--uplink-interval`, `--class-b-periodicity`, `--class-b-unicast-slots`, `--seeds`, `--only <protocol names>` (reruns those
and keeps the earlier results of the others), `--jobs`. The two LoRaWAN runs take about three minutes
each, the sequential SF scheme on LoRaWAN about two,
the others seconds.

One seed is one campaign: a deployment of its own, and the seed of every protocol's own random
choices. `--seeds 1-100` runs a hundred of them (numbers and ranges, `--seeds 1 2 5-8`), all
protocols of all campaigns side by side over `--jobs` processes. Results go to
`data/<scenario>/`, the scenario name ending in `_loss<share>` when there is loss (and likewise
for the exponent, shadowing and sensitivity):

| File | Contents |
|---|---|
| `seed<n>/layout.csv` | the node positions handed to every protocol in that campaign |
| `seed<n>/comparison_nodes.csv` | one row per protocol and device: time and energy per radio state |
| `seed<n>/comparison_summary.csv` | one row per protocol, for that campaign |
| `seed<n>/<protocol>/` | that protocol's own output and `output.log` |
| `comparison_campaigns.csv` | one row per campaign and protocol |
| `comparison_summary.csv` | one row per protocol, over all campaigns |
| `comparison.png` | energy per device and fleet update time per protocol |

The three files of the scenario are worked out from every `seed<n>/` found in it, not only
those of the last run, so campaigns can be added later (`--seeds 2-100` after `--seeds 1`). A
campaign is one sample: the mean of a protocol is the mean of its campaign means, and the
confidence intervals (`energy_ci_j`, `fleet_time_ci_h`: half the width of the 95% interval,
Student's t) are those of that mean, empty with one campaign. `energy_min_j` and
`energy_worst_j` are the best and worst device of all campaigns. A campaign of which a protocol
fails is reported and left out.

## Protocols

| Name | Protocol | Implementation |
|---|---|---|
| `ews_burst12` | EWS multi-packet download, 12 fragments per burst (the firmware's own 2 per burst is commented out in `main.py`) | `examples/ews_fuota` |
| `lorawan_class_b`, `lorawan_class_c` | LoRaWAN FUOTA (TS003, TS004, TS005) | `examples/lorawan_fuota` |
| `sequential_sf_lorawan_sf7_8` | Rateless multicast over a spreading factor ladder (Borkotoky 2025), as a campaign on the LoRaWAN stack | `papers/fuota-sequential-sf-2025-lorawan` |
| `broadcast_only`, `broadcast_unicast` | Raw LoRa broadcast with bitmap repair (Malumbres 2024) | `papers/fuota-unicast-broadcast-2024` |

## What is the same for all

- **Deployment:** nodes spread uniformly over a disc around one gateway, from one seed.
- **Firmware:** the same size, as arbitrary bytes.
- **Transmit power:** 14 dBm for every device. The EWS sensors send at 10 dBm in the real
  system (`--ews-tx-power 10`), which costs them 4 dB of range on the uplink.
- **Channel:** log-distance path loss (exponent 3.2 by default) and no fading, SF7 at 125 kHz.
  `--shadowing 4` adds log-normal shadowing with that standard deviation in dB, drawn anew for
  every frame at every receiver.
- **Receivers:** every radio has the same sensitivity, `--sensitivity` in dBm at SF7 (-105 by
  default) and 2.5 dB better per spreading factor up. With the default 400 m and exponent a
  14 dBm frame still has 4.5 dB to spare at the edge, so without shadowing or `--loss` nothing
  is lost and no repair mechanism is exercised.
- **Frame loss:** `--loss 0.05` makes every receiver lose 5% of the frames, whatever the link
  budget. The radio channel applies it (`frame_loss` of `LoraPhyLayer`), so it is the same for
  every protocol: each receiver draws for itself, in both directions, and for every kind of
  frame, the setup commands, acknowledgements and beacons included. A lost frame is one the
  receiver never acquires, as if it had drowned in the noise.
- **Energy model:** worked out afterwards from the time every device's radio spent in each
  state (`simulator/lora/radio_usage.py`), with the EWS sensor's levels for every protocol:
  receive 17.3 mW, transmit 54 mW at 10 dBm and 162 mW at 14 dBm, 18 mW for the MCU whenever
  the radio is not off, 5 µW asleep, and 752 µJ for every time the radio is opened and closed
  again (`cmp_radio_startups`): a device that sleeps between its receive windows pays that per
  window.
- **Periodic traffic:** every device sends a frame of its own once per hour
  (`--uplink-interval`), update or no update: the ping of an EWS sensor, the application
  uplink of a LoRaWAN device, a small data frame of a node of Malumbres.
- **What counts as the update:** from the start of the FUOTA process for a device until it
  holds the complete image. For EWS and LoRaWAN that start is the periodic uplink that brings
  the device its first command of the update, for Malumbres the gateway's first frame. The
  periodic traffic before that is not counted, what falls inside is. A device that never gets
  the image is charged until the end of the run.

## What differs, on purpose

- **Duty cycle:** the gateways of the papers and of LoRaWAN keep to 1% per transmitter. EWS has
  its own rule, 100 s of bursts per channel before hopping. Class B ping periodicity 6 (two
  ping slots per beacon period) is what keeps that gateway under 1%.
- **Class B unicast ping slots:** a LoRaWAN device in Class B also opens ping slots of its
  own, which carry nothing during the update. It opens one per beacon period here
  (`--class-b-unicast-slots`), the fewest LoRaWAN allows. With the 16 that are the simulator's
  default, a Class B update costs 14.5 J instead of 7.74 J.
- **Schedule:** EWS updates four sensors per hour (`--ews-updates-per-hour`), one after the
  other, so its fleet time is a quarter of the number of sensors in hours by design. Four
  transfers of 100 kB are what its duty cycle rule has room for: 668 s of the 700 s per hour
  (see `examples/ews_fuota`). For an EWS sensor the update starts with the ping that moves its
  ping slot, half an hour to almost an hour before the transfer; the other protocols start for
  every device at once.
- **Fragment size:** each protocol keeps its own frame format: 250 B of firmware per frame for
  EWS, 189 B for Malumbres, the largest that fits a DR5 frame for LoRaWAN FUOTA (219 B).
- **Receivers:** the nodes of Malumbres listen without pause, as that paper assumes, which is
  what their energy consists of.
- **Sequential SF on LoRaWAN:** the paper's scheme with what the paper leaves out: LoRaWAN
  multicast frames carrying TS004 fragments, the group and the schedule set up with unicast
  commands, an acknowledgement as an uplink, and a device that opens a receive window per
  frame, so its energy is that of its radio like for every other protocol. The fragments have
  to fit a frame of the last spreading factor of the ladder. The ladder here stops at SF8,
  which leaves 219 B per fragment; the paper's ladder up to SF12 leaves 48 B, and is commented
  out in `main.py` together with its Class C variant. The gateway gives up after
  `--sequential-max-hours` (24 by default), which also bounds how long these runs take.
- **LoRaWAN uplinks:** a device uplinks once per hour (`--uplink-interval`), which paces the
  setup phases: most of the LoRaWAN fleet time is waiting for those uplinks. That goes for
  LoRaWAN FUOTA and for the sequential SF scheme on LoRaWAN alike.

The scheme of Borkotoky on bare radios, as the paper models it and as
`papers/fuota-sequential-sf-2025` reproduces it, is commented out in `main.py`: it has no
protocol around its frames, fragments larger than a LoRaWAN frame can carry and no traffic of
the devices' own, so its numbers do not compare with the others.

## Gaps

- The reference result below is one seed (`--seeds` runs more): it says nothing about the
  spread between deployments or loss patterns.
- Frame loss is independent per frame and the same at every distance: no bursts of loss, no
  nodes with a worse link than others.
- What a lost frame costs a receiver follows from each protocol's own energy accounting. The
  sequential SF scheme is charged the preamble of a frame it does not acquire, a duty cycled
  receiver of EWS or LoRaWAN Class B keeps its window open as it would for any missing frame.

## Reference result

50 nodes within 200 m, 100 kB image, path loss exponent 3.5 and 4 dB of shadowing:

```bash
pipenv run python papers/fuota-comparison/main.py --nodes 50 --radius 200 --exponent 3.5 --shadowing 4
```

Every protocol updates all 50 devices.

| Protocol | Energy per device | Worst device | Receiver on | Fleet updated after |
|---|---|---|---|---|
| EWS, 12 fragments per burst | 6.55 J | 7.90 J | 178 s | 14.0 h |
| Sequential SF on LoRaWAN, SF7-8 | 6.84 J | 7.11 J | 174 s | 13.9 h |
| LoRaWAN FUOTA, Class B | 8.04 J | 9.49 J | 196 s | 17.6 h |
| LoRaWAN FUOTA, Class C | 601 J | 624 J | 4.7 h | 13.9 h |
| Broadcast only | 792 J | 954 J | 6.2 h | 7.5 h |
| Broadcast + unicast | 868 J | 1130 J | 6.8 h | 8.9 h |

- Opening the radio for every receive window is what separates the duty cycled protocols: an
  EWS sensor opens it 4 times for an update, the sequential SF scheme 491 times
  (0.37 J), LoRaWAN Class B 950 times (0.72 J).
- For the LoRaWAN protocols the update starts with a device's first uplink, which brings it
  the first setup command, and the 13 to 17 hours until it holds the image are mostly the
  setup waiting for further uplinks. Those uplinks and the sleep in between are inside the
  measurement: about 0.5 s of transmitting and 0.15 to 0.3 J of sleep per device.
- EWS updates four sensors per hour, so 50 sensors take 13 hours and the half hour to the
  first transfer. Two transfers failed on a lost acknowledgement and were done again an hour
  later, which is the 7.90 J of the worst device. The gateway's busiest pool channel carried
  100.3 s of frames within an hour.
- The shadowing costs a frame now and then even at 200 m, which shows as the spread between
  the mean and the worst device.

The same deployment with `--loss 0.05`, from a run of 28 November 2026 whose data is no longer
kept (the table above is of 3 December), with EWS still at one sensor per hour:

| Protocol | Energy per device | Worst device | Receiver on | Fleet updated after |
|---|---|---|---|---|
| Sequential SF on LoRaWAN, SF7-8 | 7.28 J | 7.64 J | 184 s | 17.1 h |
| EWS, 12 fragments per burst | 7.43 J | 16.3 J | 201 s | 62.6 h |
| LoRaWAN FUOTA, Class B | 9.88 J | 11.4 J | 245 s | 20.9 h |
| LoRaWAN FUOTA, Class C | 635 J | 660 J | 5.0 h | 17.0 h |
| Broadcast only | 1200 J | 1490 J | 9.4 h | 11.7 h |
| Broadcast + unicast | 1860 J | 3020 J | 14.6 h | 23.8 h (49 of 50 updated) |

- The sequential SF scheme hardly notices: its tenth of spare fragments at SF7 covers a loss
  of 5%.
- The energy of an EWS update includes the transfers that failed before the one that
  completed.
- Broadcast + unicast leaves one device without the image; it is charged until the end of the
  run.
