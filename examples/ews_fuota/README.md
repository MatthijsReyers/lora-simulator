# EWS FUOTA energy scenario

What a firmware update over the air costs an EWS sensor. Sensors ping the gateway once per hour,
each in its own static slot at the start of the hour. Once per hour the gateway updates one
sensor, in three steps, so that no ping falls inside a transfer:

1. The ACK of the sensor's regular ping carries `SET_PING_SCHEDULE`, which moves its ping to
   the FUOTA moment, well away from the ping slots (half past by default). The sensor confirms
   and pings again at that moment, in the same hour: a sleeping sensor has to start every
   exchange itself.
2. The gateway answers that ping with `MP_START` and pushes the firmware image with the
   multi-packet protocol.
3. An hour later the sensor pings at the FUOTA moment once more; that ACK carries
   `SET_PING_SCHEDULE` back to its static slot.

This is not a functional copy of the sensor and gateway. It puts the same bytes on air, in the
same order, on the same channels, and keeps the sensor's receiver on for the same windows.

## Running

From the repository root:

```bash
pipenv run python examples/ews_fuota/main.py --sensors 10 --hours 24 --image-bytes 100000
```

Other options: `--burst-packets` (fragments per burst, default as many as fit in 1 s),
`--updates-per-interval` (sensors updated per hour, default 1),
`--fuota-offset`, `--ping-interval`, `--ping-slot`, `--sf`, `--downlink-loss`, `--uplink-loss`,
`--frame-loss`, `--seed`, `--out`.
Results go to `examples/ews_fuota/data/<run name>/`. To draw who transmits when and on which
channel (`timeline.png` in the run directory):

```bash
pipenv run python examples/ews_fuota/timeline.py examples/ews_fuota/data/<run name>
```

| File | Contents |
|---|---|
| `radio_log/gateway.csv`, `radio_log/sensor_NN.csv` | every radio event of one device |
| `cycles.csv` | one row per sensor wake-up: kind, outcome, time awake, energy |
| `sensors.csv` | per sensor totals: TX/RX time and the energy split |

### Radio log

Columns: `time_s, end_s, channel_mhz, event, bytes, frame, duration_ms`.

- `tx` and `rx` are frames. `time_s` is the first symbol and `end_s` the last, so a capture that
  timestamps received frames at their end compares against `end_s`.
- `rx_window` (sensors) is the receiver being on, from opening to closing.
- `cca` (sensors) is a clear channel assessment, `frame` says `free` or `busy`.

## Files

| File | Contents |
|---|---|
| `frames.py` | frame layouts and sizes |
| `scenario.py` | all parameters, the sensor power model, the radio log |
| `sensor.py` | ping exchange and the receiving side of the download |
| `gateway.py` | ACKs and the sending side of the download |
| `main.py` | builds the run and writes the results |
| `timeline.py` | chart of the transmissions per device |
| `burst_sweep.py` | runs a range of burst sizes and charts the energy per update |

## What is modelled

All frames: SF7, 125 kHz, CR 4/5, 8 symbol preamble, explicit header, CRC, no IQ inversion.
Sensor 10 dBm, gateway 14 dBm. No encryption or MIC.

| Frame | Direction | Bytes | Channel |
|---|---|---|---|
| PING | sensor to gateway | 3 | 868.3 MHz |
| ACK | gateway to sensor | 3 | 868.3 MHz, 60 ms after the uplink |
| ACK + SET_PING_SCHEDULE | gateway to sensor | 11 | 868.3 MHz, in place of the ACK |
| ACK (confirmation) | sensor to gateway | 3 | 868.3 MHz |
| MP_START | gateway to sensor | 6 | 868.3 MHz, in place of the ACK |
| ACK (accept) | sensor to gateway | 3 | 868.3 MHz |
| FRAGMENT | gateway to sensor | 5 + up to 250 | pool |
| ACK / MP_MISSING | sensor to gateway | 3 / 4 + 2 per ID | pool |
| MP_HIGHEST | gateway to sensor | 6 | pool |
| MP_CANCEL | gateway to sensor | 4 | pool |

- After a transmission of its own a sensor keeps its receiver closed for 50 ms:
  the gateway does not answer sooner. The window still ends when it would have, and the MCU
  stays awake meanwhile.
- Ping: CCA, transmit, 200 ms window that closes at the first frame. Up to 5 attempts with a
  backoff of 100 ms times the attempt plus up to 100 ms jitter.
- Download: bursts of at most 1 s with 20 ms between fragments (2 fragments at SF7), an answer
  after every burst, 3.4 s windows restarted at every frame, three empty windows give up.
- Both sides move to the next of the seven pool channels (863.1 to 864.3 MHz) after 100 s of
  burst time on one channel; the sensor mirrors the gateway's count as the firmware does.
- Without an answer for 1.5 s the gateway sends MP_HIGHEST, three times, then MP_CANCEL.
- After its last answer the sensor listens for one more full window.

Sensor energy follows the firmware's own model (`libs/energy`, 3.6 V): receive 17.3 mW,
transmit 54 mW at 10 dBm, MCU 18 mW while awake, 5 µW asleep, 752 µJ per radio session.

## Several updates per hour

`--updates-per-interval 4` has the gateway update four sensors per hour instead of one: the
lowest four net IDs that still need the image, each moved to a FUOTA moment of its own. The
moments are spread evenly from `--fuota-offset` to the end of the hour (450 s apart by default),
and within a moment sensors are staggered by one ping slot per net ID as before.

What bounds the number is the airtime the pool allows: 100 s per hour on each of the seven
channels. A 100 kB image is 160 s of fragments, 167 s as the dwell count has it (it includes
the gaps within a burst), so four transfers fit in the 700 s and five do not. To keep every
channel within its 100 s the gateway does two things it does not do for one update per hour:

- **The channel rotation carries over.** A transfer goes on at the pool channel, and with the
  dwell count, the previous one ended with. Starting every transfer on the first channel, as
  the firmware does, would put 400 s there. The sensor has to know where to begin, so
  `MP_START` is 3 bytes longer: the pool channel and the dwell counted against it, in units
  of 10 ms.
- **A transfer that does not fit is put off.** Before `MP_START` the gateway adds up the
  bursts of the hour that would end with this transfer; if a transfer without repeats would
  take that over 700 s, the sensor is moved back to its static slot and offered the update in
  the next hour. Because the channels are used in turn, staying within the total keeps each
  channel within its share, give or take the burst that crosses the 100 s (a hop happens
  between bursts).

`main.py` prints the most the gateway transmitted on one pool channel within any one hour,
counted from its radio log, and how many updates were put off.

## Assumptions and gaps

- **Several updates per hour are not in the firmware.** Neither the extra bytes of `MP_START`
  nor a rotation that carries over exist there; with `--updates-per-interval 1` neither is
  used and the frames are the firmware's.
- A sensor that acknowledges the burst after which the channel changes moves on, and comes back
  to look for the gateway only after a full receive window without a frame. When that
  acknowledgement is lost the gateway asks three times, 1.5 s apart, on the old channel and
  cancels: with bursts of 12 the window is 7.4 s and the sensor is back too late, so the
  transfer fails and is offered again an hour later.

- **The gateway's FUOTA sender was not available.** Burst size, the 20 ms gap, the 1.5 s answer
  wait, three asks and the 100 s dwell are the sensor firmware's mirror of it
  (`libs/transport/src/download.rs`).
- Not fixed by any code, set in `scenario.py`: the gateway waits 60 ms after an answer before the
  next burst, the sensor needs 10 ms to reopen its radio before the accept, a CCA takes 2 ms.
- The image size is a parameter; neither repository defines one.
- How a sensor gets back to its static slot after the update is an assumption: it pings at the
  FUOTA moment once more, an hour later, and is moved back in that ACK. To keep that ping out of
  the next sensor's transfer, sensors are staggered by one ping slot at the FUOTA moment as well.
- With `--burst-packets` the sensor's receive window grows with the burst (answer wait + burst
  + one packet + margin), as it would have to; the real firmware has the 1 s burst built in.
- A ping that does arrive while a transfer is running (a transfer that outlasts the hour) gets
  no ACK.
- When a sensor does not hear `MP_START` it repeats its ping, but the gateway is waiting for the
  accept by then and does not answer: the sensor uses up its attempts and the update is offered
  again an hour later. Whether the real gateway repeats `MP_START` is not known. The gateway
  counts this as a failed transfer; in `cycles.csv` it is a ping without an answer, not a failed
  update.
- Any frame ends a sensor's receive window, also one that is not for that sensor. During a
  download such a window counts as an empty one.
- `--downlink-loss` drops frames at the sensor and `--uplink-loss` at the gateway, as if they
  were never heard: a flat share of the frames, whatever their length or signal strength.
- `--frame-loss` is the same kind of loss applied by the radio channel instead, to every frame
  at every receiver. It is what the protocol comparison (`papers/fuota-comparison`) uses, so
  that all protocols lose frames in the same way.
- Flash writes, image verification and the reboot cost nothing: the firmware does none of them
  yet.

## Reference result

10 sensors, 24 h, 100 kB image (400 fragments), no loss:

| Wake-up | Time awake | Energy |
|---|---|---|
| Ping, acknowledged | 0.125 s | 5.43 mJ |
| Ping, slot moved (twice per update) | 0.178 s | 9.03 mJ |
| Update | 186.2 s | 6.63 J |

Fragments per burst, same run otherwise:

| Burst | Receive window | Time awake | Energy per update |
|---|---|---|---|
| 1 | 3.40 s | 201.0 s | 7.20 J |
| 2 (default) | 3.40 s | 186.2 s | 6.63 J |
| 4 | 4.06 s | 179.5 s | 6.36 J |
| 8 | 5.74 s | 177.5 s | 6.28 J |
| 16 | 9.09 s | 179.0 s | 6.33 J |
| 32 | 15.81 s | 184.8 s | 6.53 J |

Larger bursts save answers and turnarounds, but the last window, which runs to its timeout,
grows with the burst.

To rerun that sweep and draw it, one line per level of frame loss (applied in both directions)
(`data/burst_sweep/burst_sweep.png`):

```bash
pipenv run python examples/ews_fuota/burst_sweep.py --bursts 1 2 4 8 16 32 --losses 0 0.05 --seeds 3
```

Under loss the energy per update includes the transfers that failed on the way to it.
