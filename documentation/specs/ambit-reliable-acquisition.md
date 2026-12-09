# Ambit acquisition: reliable device protocol and simulator

## Decision and status

| Field | Value |
| --- | --- |
| Revision | 0.6, 2026-12-09 (closing Module 2 mid-run: LEDs off before ports close, exit waits for the stop; Q20, Q43) |
| Decision owner | David Del Val |
| Status | Accepted by David on 2026-12-09, conditional on an independent review with its findings fixed. The review's two blockers and nine should-fix items are resolved in this revision (see [Approval](#approval)). D1 to D5 are adopted as recommended below. |
| Evidence | Firmware behavior is read from source (`hjc2023/ambit` at `64b3bf7`, `Jan-IngenHousz-Institute/ambit` at `18ebf07`). Runtime behavior is confirmed by one lab transcript (the client notebook, cell 13 output). The transcript's message format points to hjc firmware 0.0.5 to 0.0.7 (inference); the exact build is unknown. No pulser firmware is available. |

**Recommendation.** Rewrite the Module 2 Ambit host code as a small tolerant protocol layer that classifies every line the firmware can print. Ship it with a Python simulator of the Ambit and the LED pulser, with fault injection, that runs in CI. The host keeps the run going through the firmware's recoverable warnings, wakes the device before talking to it, and ends a run cleanly when the device ends it.

**Strongest alternative: patch the current parser to skip `[E]` lines.** That fixes the reported crash in a few lines. It leaves the startup failures, the 30 s watchdog, late-reply misattribution, the metadata collision and the misleading cleanup errors in place, and it adds no test that could catch the next one. The current tests use an idealized fake that never emits warnings, temperature lines or wake bytes, so they would keep passing.

### Decisions

| ID | Question | Adopted answer | Affects |
| --- | --- | --- | --- |
| D1 | When the device ends a run (`NOT ENOUGH IN FIFO`, unexpected `Stop` or `Exit`, reboot), does the app stop or restart the run? | Stop, keep the data, say why. Revisit after the lab capture shows how often it happens. | AC4 |
| D2 | What happens when the user closes the Ambit window or Module 2 during a run? | Ask "Stop the run and save?" Yes stops cleanly; No keeps the window open and the run going. | AC14 |
| D3 | Protocol waits of 30 s or more trip the firmware watchdog. Keep the run alive with `T` or reject such protocols? | Keep alive with `T` every 20 s. | AC7 |
| D4 | Where does the per-reading warning flag go? | A `flags` column in the app CSV; notebook-format export unchanged, counts in metadata. | AC1 |
| D5 | A `hello` reply that has `NEW` and `Ready` but no known version form. | Run with the tolerant parser, record `unknown` and the raw reply. | AC13 |
| D6 | What does the offset button ask the user before measuring? | Ask them to put the blank (no chlorophyll) in front of the Ambit, as the notebook's offset procedure says. Drop the prompt if the client says nothing changes between the offset and the sample. | AC16 |
| D7 | Does the offset measurement drive the LED pulser? | No. The notebook's offset protocol has no external-light steps, and a pulser that does not answer (failure 3) must not block the offset. | AC16 |

## Contents

- [Decision and status](#decision-and-status)
- [Problem and affected users](#problem-and-affected-users)
  - [Known bugs](#known-bugs)
- [Scope and non-goals](#scope-and-non-goals)
- [Acceptance criteria](#acceptance-criteria)
- [Blast radius](#blast-radius)
- [Architecture](#architecture)
- [Program design](#program-design)
  - [Ambit contract](#ambit-contract)
  - [Firmware versions](#firmware-versions)
  - [Startup and wake](#startup-and-wake)
  - [Run states](#run-states)
  - [LED pulser contract](#led-pulser-contract)
  - [Offset measurement](#offset-measurement)
  - [Ports, files and errors](#ports-files-and-errors)
  - [Interruptions and recovery](#interruptions-and-recovery)
  - [Modules and interfaces](#modules-and-interfaces)
  - [Simulator](#simulator)
- [QA and verification](#qa-and-verification)
  - [Q15 results](#q15-results)
- [Reliability objectives](#reliability-objectives)
- [Observability](#observability)
- [Approval](#approval)

## Problem and affected users

Researchers run measurement protocols on the Ambit from Module 2's "Ambit acquisition" dialog, optionally driving an external LED pulser. In the lab:

1. Runs stopped after one or a few readings with an "extra 4 bytes" error.
2. A run refused to start with "Metadata file already exists".
3. The external lights never turned on. Cleanup then failed with "Timed out waiting for an Ambit response" while turning off the external LEDs, which is the pulser, not the Ambit.
4. The port lists showed duplicate, unlabeled entries (`COM4, COM12, COM1, COM13, COM4`).
5. Measuring the signal offset takes a whole separate run. The researcher runs the offset protocol, saves it, finds the file again, and copies the mean into the real run (reported by the client).

### Known bugs

Every bug this work fixes. Line numbers are in `apps/legacy/Code/Module_Main_1_3/Application/mainUI/` at `a22b7734`.

| ID | Bug | Evidence | Seen in lab |
| --- | --- | --- | --- |
| B1 | Any line not starting with `T:` aborts the run. The firmware prints `[E] Extra N byte in FIFO` on its own line, then still sends the measurement (`PAM.cpp:697-716`). | `ambit_controller.py:188-191`; notebook cell 13 shows the sequence | Yes (failure 1) |
| B2 | One reply slower than 0.5 s aborts the whole run. | `ambit_controller.py:335`, `_read_line` raises at `:170` | Possibly |
| B3 | Nothing is drained before a trigger, so a late reply is recorded as the next reading, shifting every later reading by one. | `ambit_controller.py:331-336` | Unknown |
| B4 | A reading with `R=0` aborts the run. | `ambit_controller.py:349-352` | No |
| B5 | `hello` is sent to a device that may be asleep. The firmware loses the bytes that wake it, so `hello` arrives corrupted and startup times out. | `ambit_controller.py:298`; `ambit-1.ino:91,130-144`; ESP-IDF sleep docs | Possibly ("works sometimes") |
| B6 | The `hello` check requires `NEW Name`, which fails on every JII firmware release. | `ambit_controller.py:299`; `J src/do_command.h:101-111` | No (lab unit is likely hjc) |
| B7 | A wait of 30 s or more lets the firmware watchdog end the run; the next trigger then times out and aborts. No current protocol waits that long. | `ambit_controller.py:310-311`; `PAM.cpp:631-635` | No |
| B8 | Choosing "Replace" in the save dialog still fails, because the CSV is opened with mode `x` and the metadata file must not exist. | `ambit_controller.py:259-267`; `ambit_ui.py:241` | Yes (failure 2) |
| B9 | The app talks to the pulser differently from the notebook in two ways. It sends one newline where the notebook sends two (`DAC,4,50,\n\n`; the notebook's `_wait_for_line` appends `\n` to commands that already end in one). And it requires the `Done` reply to end with a newline, where the notebook's `_readline` returns partial text on timeout. Either difference could make every pulser command time out in the app and work in the notebook. | `ambit_controller.py:138-141,158-170` vs notebook cell 3 | Candidate cause of failure 3 |
| B10 | The first pulser command goes out immediately after opening, with 1 s to answer. A pulser that is still starting up aborts the run before any measurement. The notebook's first pulser command comes seconds later. | `ambit_controller.py:290-292`; notebook cell 13 | Candidate cause of failure 3 |
| B11 | Timeout messages say "Ambit" for pulser failures. | `ambit_controller.py:170,181` | Yes (failure 3) |
| B12 | Port lists show bare `COMn` names and can show duplicates. | `ambit_ui.py:157-175` | Yes (failure 4) |
| B13 | Closing a window during a run stops it without asking and waits for the worker with no time limit. Esc hides the dialog without stopping the run (inference from `QDialog.reject`). | `ambit_ui.py:324-345`; `module2.py:195-203` | Unknown |
| B14 | After a crash the pulser LEDs stay on and the Ambit may still be mid-run; the next start does not clean up. | `ambit_controller.py:290-303` | Unknown |
| B15 | The notebook-format export drops negative values (`isdecimal`). JII firmware prints signed `F` and `B`. | `ambit_controller.py:223-226` | No |
| B16 | The Ambit tests never run in CI (`testpaths = tests`), and their fake device never sends warnings, temperature lines, idle bytes or delays. | `apps/legacy/pytest.ini`; `testing/test_ambit.py` | n/a |
| B17 | The offset needs its own run: choose a file name, run `signal_offset_protocol.json`, pick that CSV with "Calculate offset from baseline CSV", and confirm. The notebook does the same by hand: run the protocol, print `data['S'].mean()`, paste it into `OFFSET`. | `ambit_ui.py` `calculate_baseline`; notebook cells 8, 13 (`OFFSET = 815.52`) and 14 | Yes (failure 5) |
| B18 | "Calculate offset from baseline CSV" rejects an app CSV that has a missed reading, because the missed row has an empty `S`. Introduced by the missed-row format (D4), found while designing AC16. | `baseline_mean` in `ambit_controller.py` | No (new) |

**About the external lights.** Without the pulser firmware or a capture of its replies, the cause of failure 3 cannot be proven from here. What is known: the timeout occurred on `LED_OFF,0`, the first command the app sends, so no light command was ever confirmed. B9 and B10 are the differences between the app and the notebook that would produce exactly this error, and both are fixed here by matching the notebook. Even the notebook is no proof that the pulser answers `Done`: it ignores the result of its on and off commands, and the saved output contains no pulser reply. The other possibilities are a hardware fault, which the lab reported, and a pulser reset on port open. The transcript (AC11) and the light test (AC15) narrow it down on the next lab visit; only a person watching the lights can confirm they work (Q34).

**What the lab transcript shows about the notebook.** The only saved notebook output (cell 13) is 15 measurement lines and one `[E] Extra 4 byte in FIFO` line, printed by the final wait for `Stop`. So when the protocol ended, 15 replies were still unread: the notebook was 15 readings behind (measured). The notebook reads exactly one line per `G` and drops any line that is not a measurement, so each `[E] Extra` line puts it one reading further behind for the rest of the run (inference from notebook cell 3 `Trigger`). Its saved `T`, `S` and `R` values are real readings, but the `ACT`, `Blue` and `Red` labels beside them belong to a trigger up to 15 readings later, which is 0.75 to 1.5 s at Protocol_5's intervals and longer than each saturation-flash phase. Researchers who analyzed notebook data from this unit should know; the app must never do the same (AC6).

The outcome researchers need: a protocol, once started, records every reading the device produces. Recoverable device warnings don't end it. When something does end it, the data so far is saved, and the message names the device and the cause.

## Scope and non-goals

In scope:

- Ambit and pulser host code in `apps/legacy/Code/Module_Main_1_3/Application/mainUI/` (`ambit_controller.py`, `ambit_ui.py`), with the same protocol JSON format.
- A Python simulator for both devices, usable in-process by tests and by a demo that runs the real dialog against it. A TCP transport is deferred (see [Simulator](#simulator)).
- Tests collected by the existing `legacy-checks` CI job.
- Detecting the Ambit firmware variant and recording it in run metadata.

Non-goals:

- Changing either device's firmware.
- The Tauri desktop app. This is a Python, throwaway-acceptable fix for the legacy app.
- Modeling pulser behavior beyond the commands and replies seen in the client notebook.
- Capturing lab sessions. That is planned separately; this design makes its output replayable (see [Observability](#observability)).
- The Module 1 and 2 bugs in issues [#72](https://github.com/ddelvalfraire/cousins-lab-tools/issues/72), [#73](https://github.com/ddelvalfraire/cousins-lab-tools/issues/73), [#74](https://github.com/ddelvalfraire/cousins-lab-tools/issues/74) and [#75](https://github.com/ddelvalfraire/cousins-lab-tools/issues/75). They are fixed in the same effort as separate changes, each with the regression test its issue asks for; their issues are the specification.

## Acceptance criteria

| ID | Criterion | Verified by |
| --- | --- | --- |
| AC1 | An `[E] Extra N byte in FIFO` line does not end the run. The next measurement is recorded and flagged. | Q1 |
| AC2 | Temperature lines (`T:<ms>,o:...`) are never recorded as measurements. | Q2 |
| AC3 | Unrecognized lines and non-ASCII bytes (including the idle byte `0x85`) are logged and ignored. | Q3 |
| AC4 | When the device ends the run, the app saves the data so far, records why in the metadata, and tells the user in one sentence that names the Ambit. | Q4, Q5 |
| AC5 | Starting a run succeeds against a device that is asleep, has just booted, or is awake. | Q6, Q7 |
| AC6 | Every trigger is resolved before the next one is sent: its measurement is recorded, or it is recorded as missed after the liveness check, or the run ends. Each recorded measurement carries the light settings that were in force when its trigger was sent. A reply is never recorded against a later trigger. | Q8, Q18, Q28 |
| AC7 | A protocol with a wait or sampling interval of 30 s or more completes without the firmware watchdog ending the run (D3), and a device that ends the run during a wait is noticed before the next protocol step runs. | Q9, Q30 |
| AC8 | Opening the pulser does not depend on it surviving a reset. Commands use the notebook's exact bytes. Losing the pulser during a run ends the run, keeps the data and names the pulser and its port. | Q10, Q11, Q25 |
| AC9 | Confirming "Replace" in the save dialog replaces the CSV and every sidecar file (metadata, transcript, notebook CSV). The default file name is timestamped. | Q12 |
| AC10 | Each port appears once, labeled with its role and USB serial number. | Q13 |
| AC11 | Every run writes a timestamped raw serial transcript next to the CSV. | Q14 |
| AC12 | All new tests are collected by `pytest` in the `legacy-checks` CI job, and the regression tests fail against the current host code for AC1 to AC9. | Q15 |
| AC13 | Runs work on hjc and JII firmware, and the metadata records the detected version or `unknown`. | Q16, Q17 |
| AC14 | Every way a run can be interrupted (window closed, Esc, app closed, app killed, cable pulled, port busy, file write failure) keeps the readings already flushed, leaves a metadata status that says what happened, and leaves both devices usable for the next run. The window stays responsive and closes within 5 s of a confirmed close. | Q19 to Q24, Q31, Q32, Q43 |
| AC15 | The dialog has a "Test external lights" button that turns each pulser channel on at a low level for 1 s and off again, and shows every byte the pulser sent back. | Q25 |
| AC16 | One "Measure offset" button measures the offset: it asks for the blank (D6), runs the notebook's offset protocol, fills the offset field with the mean `S`, and shows how many readings it used and how much they varied. The readings are saved like any run. A measurement that fails, is stopped or records no reading leaves the offset field unchanged. The next run's metadata records where its offset came from. | Q36 to Q41 |
| AC17 | "Calculate offset from baseline CSV" accepts an app CSV with missed readings and averages the recorded ones. | Q42 |

## Blast radius

Directions: the dialog and `module2.py` call the host code; the host code consumes the two serial devices; the CSV, metadata JSON and optional notebook CSV are consumed by researchers and the notebook workflow.

| Contract | Who is affected | Change | Evidence |
| --- | --- | --- | --- |
| `run_protocol(...)` signature | `AmbitWorker` in `ambit_ui.py` | Gains `clock` and `open_port` parameters with production defaults. Same positional call. | Only caller, by search |
| App CSV columns | Researchers' analysis scripts | Adds a trailing `flags` column (D4). A missed reading is a row with the host timestamp, the light settings, empty measurement fields and `flags` = `missed`. Readers that select columns by name are unaffected; readers that assume a fixed column count, or a number in every `S` cell, break. | Inferred; no in-repo reader found |
| Notebook-format CSV | Notebook analysis workflow | Same columns. Missed readings are left out, as the notebook leaves out a failed trigger. Values come from the tolerant parser, so a glued `Extra` prefix no longer hides the `T` field and negative numbers survive. | `ambit_controller.py:206-231` |
| Metadata JSON | Researchers | Adds `status`, `end_reason`, `firmware`, counts of flagged and missed readings. | n/a |
| `run_protocol(...)` keyword `offset_source` | `AmbitWorker` | New optional keyword; metadata gains `offset_source`. Calls without it record `{"type": "entered"}`. | Only caller, by search |
| Port combo values | Users with remembered port text | Items show labels; the port path is in `itemData`. | `ambit_ui.py:157-175` |
| Tests and CI | `legacy-checks` job | New tests under `apps/legacy/tests`. `testing/test_ambit.py` is outside `testpaths` and never ran in CI; it is replaced. | `apps/legacy/pytest.ini` |
| PyInstaller build | Windows bundle | No new runtime dependency. The simulator lives in `tools/` and is not bundled. | `LabView_modules.spec:26` |

Search covered the repository (`rg` for `serial`, `ambit`, `run_protocol`). Code outside the repository that reads the CSV is unknown.

## Architecture

```mermaid
flowchart LR
  UI["AmbitDialog / AmbitWorker<br/>(Qt thread)"] -->|"run_protocol(...)"| RUN["protocol runner"]
  RUN -->|"wake, start, trigger, stop"| AS["AmbitSession"]
  RUN -->|"set level, on, off"| PS["PulserSession"]
  AS -->|"bytes via SerialLike"| P1["pyserial: Ambit COM port<br/>CH9102F 1A86:55D4"]
  PS -->|"bytes via SerialLike"| P2["pyserial: pulser COM port<br/>ESP32-S3 303A:1001"]
  AS -.->|"tests: in-process"| SIM["simulator models"]
  PS -.->|"tests: in-process"| SIM
  RUN -->|"rows, metadata, transcript"| FILES["CSV + .metadata.json + .serial.jsonl"]
```

The runner owns the protocol schedule and the files. Each session owns one device: its byte stream, its state and its error messages. Neither session knows about the other. The serial port is the trust boundary: everything read from it is untrusted text, classified and never evaluated.

## Program design

### Ambit contract

Facts from `hjc2023/ambit` unless marked. Line numbers refer to that repository.

| Host sends | Device mode | Device does | Source |
| --- | --- | --- | --- |
| `0xFF` | idle loop | Discarded. Used only to wake the UART. | `ambit-1.ino:127` |
| `hello\n` | command | Prints `NEW Name Here Ready`. | `do_command.h:70-75`; other variants in [Firmware versions](#firmware-versions) |
| `ww\n` | command | Prints `Start`, enters the run loop, prints `Run`. On exit prints `Stop`, then `Exit`. | `do_command.h:78-82`, `PAM.cpp:627,735` |
| `G` | run | Sets a flag, so several queued `G`s produce one measurement. Resets the watchdog. | `PAM.cpp:642-644` |
| `A` + 1 byte | run | Reads the value byte only if it arrived within 1 ms. 3 or less turns the actinic light off. A value that arrives late is parsed as a command: 69 stops the run, 71 triggers, 84 measures temperature. | `PAM.cpp:648-677` |
| `T` | run | Prints `T:<ms>,o:<obj>,a:<amb>,d:<ms>`. Resets the watchdog. | `PAM.cpp:655-661` |
| `E` | run | Ends the run. | `PAM.cpp:645-647` |
| anything else | run | Counted. More than 200 ends the run. | `PAM.cpp:663-666` |
| nothing for 30 s since the last `G` or `T` | run | Ends the run. | `PAM.cpp:631-635` |

Every line the host can receive during a run:

| Line | Meaning | Host action |
| --- | --- | --- |
| `T:<ms>,S:<int>,R:<int>,F:<int>,B:<int>` | Measurement | Record. |
| `T:<ms>,o:<float>,a:<float>,d:<int>` | Temperature | Log; never a measurement. |
| `[E] Extra <n> byte in FIFO` | FIFO overflow; the next measurement is still sent | Flag the next measurement `extra_fifo:<n>`. |
| `Extra <n> byte in FIFOT:<ms>,S:...` | Same warning on older hjc and JII, glued to the measurement | Record the measurement, flagged `extra_fifo:<n>`. |
| `[E] NOT ENOUGH IN FIFO` or `NOT ENOUGH IN FIFO` | Sensor short read; the run loop exits | Expect `Stop`; end with reason `sensor_short_read`. |
| `Stop` | Run loop ended | End; reason `device_stopped` unless the host sent `E`. |
| `Exit` | `ww` returned to command mode (`do_command.h:81`; `J src/do_command.h:116`) | After the host's `E`: log. Otherwise end; reason `device_stopped`, because a `Stop` was lost. |
| `BOOT`, then a timestamp | Device restarted (`ambit-1.ino:73-74`) | End; reason `device_restarted`. |
| byte `0x85` | Idle marker after boot or wake on hjc; J v1.4 dropped it (`ambit-1.ino:103,144`, `config.h:6`) | Ignore. |
| anything else | Unknown | Log and ignore. |

On hjc 0.0.5 to 0.0.7, `F` and `B` are printed as unsigned 32-bit values of `reading - 65000` (`PAM.cpp:714-716`), so a reading below 65000 would print near 4294967296. The host stores the printed value as is and flags values above 2^31 as `wrapped` (inference: none appear in the one transcript). Other versions print signed values, so the parser accepts a minus sign.

The 1 ms window for the `A` value byte is why the host sends `A` and its value in a single `write`. No current protocol uses actinic 69, 71 or 84 (measured across all 13 protocol files), so validation does not need to forbid them.

### Firmware versions

Three public lineages exist. All facts below are from the two clones; `J` marks the JII repository.

| Lineage | Versions | `hello` reply | `Extra` warning | `F`, `B` values | Sleeps on a text host |
| --- | --- | --- | --- | --- | --- |
| hjc, before 2026-03-14 | none to 0.0.4 | `NEW Name Here Ready` | `Extra N byte in FIFO`, no newline, glued to the next `T:` line | signed | yes |
| hjc `2626fad` to `64b3bf7` | 0.0.5 to 0.0.7 | `NEW Name Here Ready` | `[E] Extra N byte in FIFO` on its own line | unsigned, wraps below 65000 | yes |
| JII | v1.1.2 to v1.4.0 | `NEW <name> Ready FW:<semver>` (`J src/do_command.h:101-111`) | glued, no prefix (`J src/PAM.cpp:2312-2315`) | signed; from v1.1.4 calibrated and clamped at 0 | no (`J src/ambit-1.ino:148-249`) |

A private Ludo-lab "cloud" build answers `hello` with JSON and has no `ww`. The app rejects it with a message that names it.

**The lab unit is most likely hjc 0.0.5 to 0.0.7.** No other public commit prints `[E] Extra ...` on its own line, which is what the notebook transcript shows (inference). Those three versions have the same serial protocol: `do_command.h`, `ambit-1.ino`, `serial.cpp` and `run_esp.cpp` are unchanged across them.

The protocol differences are small, so the host does not branch on version. One tolerant implementation covers all three lineages:

- `hello` succeeds on any line containing `NEW ` and `Ready`. The current check for `NEW Name` fails on every JII release, whose default name is `AmbitV003` (`J src/nvs1.h:29`).
- A measurement is found by searching the line for `T:<ms>,S:`, so a glued `Extra N byte in FIFO` prefix becomes a flag. `NOT ENOUGH IN FIFO` is matched with or without `[E] `.
- Numbers accept a minus sign.
- The wake bytes are needed on hjc and harmless on JII, which discards `0xFF` too.

**What the version changes is the meaning of the data.** JII v1.1.4 and later report calibrated, clamped values; hjc reports raw counts. So the host records the version in the run metadata, from the best source available:

1. The `FW:<semver>` token in the `hello` reply (JII).
2. The `FW: x.y.z` boot banner (`nvs1.cpp:112-113`), when opening the port resets the board.
3. Otherwise `hjc (0.0.x, build unknown)` for `NEW Name Here Ready`, or `unknown` with the raw reply.

The host sends no other probes. The binary firmware-info command (`A0 21 02 ...`) would give the exact hjc build, but it permanently switches an hjc unit's connection type until reboot. Several text verbs fire LEDs or never return (`awake`). Details are in the [firmware version report](ambit-firmware-versions.md).

Text framing: hjc ends a command on `:` or `,` or 200 ms of silence, not on a newline (`serial.cpp`, `ambit-1.ino:185`). So a reply arrives at least 200 ms after `hello\n`, and anything sent within 200 ms of `ww\n` is glued onto it. The host waits for each reply before sending the next command.

### Startup and wake

The Ambit light-sleeps when idle: 100 ms after boot, 200 ms after a timer wake, 1 s after a UART wake, 30 s after a command (`ambit-1.ino:21,130-144,184`). It wakes on 3 rising edges on RX (`ambit-1.ino:91`). ESP-IDF documents that the character that triggers the wake, and every character before it, is lost ([ESP32-C3 sleep modes, v5.3](https://docs.espressif.com/projects/esp-idf/en/v5.3/esp32c3/api-reference/system/sleep_modes.html)). A `0xFF` frame has one rising edge (measured by counting edges in an 8N1 frame), so the host sends four `0xFF` bytes to guarantee a wake without losing any of `hello`. An awake device discards them.

```mermaid
sequenceDiagram
  participant H as Host
  participant A as Ambit
  H->>A: open port (DTR and RTS deasserted before open)
  H->>H: read and log anything pending for 100 ms
  Note over H,A: Phase 1: end a run a previous host left behind
  H->>A: FF FF FF FF
  A-->>H: 0x85 (only if it was asleep)
  H->>H: wait 50 ms
  H->>A: E
  alt device was in a run
    A-->>H: Stop, Exit (any buffered measurement first)
  else device was in command mode
    A-->>H: BAD COMMAND (after 200 ms of silence)
  else nothing within 1 s
    H->>H: continue; the hello attempts decide
  end
  Note over H,A: Phase 2: hello, up to 3 attempts
  loop up to 3 attempts
    H->>A: FF FF FF FF
    H->>H: wait 50 ms
    H->>A: hello\n
    alt reply within 1 s (hjc answers after 200 ms of silence)
      A-->>H: NEW ... Ready (FW:x.y.z on JII)
    else BOOT banner seen
      H->>H: record FW: x.y.z, wait for 0x85 or 1 s of silence (max 3 s), then retry
    else Stop or Exit seen
      H->>H: a run ended late; retry
    else no reply
      H->>H: retry
    end
  end
  Note over H,A: Phase 3: start the run
  H->>A: ww\n
  A-->>H: Start, Run (within 1 s)
```

Every phase waits for its reply, or for its deadline, before the next one sends anything. That keeps each text command separated from the next by the 200 ms the firmware needs to end it; without the wait, `E` followed by `hello` would arrive as the single unknown command `Ehello`. In a run, the firmware ignores the `0xFF` bytes as unknown input (4 of the 200 it tolerates) and `E` ends the run. Asleep, the `0xFF` bytes wake it before `E` is sent.

After 3 failed attempts the run ends with "The Ambit on COM4 did not answer. Unplug it, plug it back in, and try again."

### Run states

```mermaid
stateDiagram-v2
  [*] --> Waking
  Waking --> Ready: hello reply
  Waking --> Failed: 3 attempts without reply
  Ready --> Running: Start and Run received
  Running --> Running: measurement, temperature, warning or unknown line
  Running --> Running: missed reply, liveness check answered
  Running --> Ending: protocol done or user stop (host sends A0 then E)
  Running --> DeviceEnded: Stop, Exit, NOT ENOUGH, BOOT, liveness check unanswered, port error, pulser lost
  Ending --> Closed: Stop received, or 1 s timeout
  DeviceEnded --> Closed
  Failed --> Closed
  Closed --> [*]
```

**Invariant: one trigger outstanding.** The host never sends a `G` until the previous one is resolved: its measurement was received, or it was declared missed by the procedure below, or the run ended. The light settings recorded with a reading are the ones in force when its `G` was sent, and no light changes while a trigger is unresolved. Before each `G` the host also reads and classifies everything already buffered, so a stray line (an idle byte, a warning) never waits in front of the reply.

Trigger timing: after one `G`, the host waits up to 500 ms for a measurement line. Firmware worst case is about 101 ms of FIFO polling (`PAM.cpp:686-691`), so 500 ms covers USB latency with margin (inference). A measurement with `R:0` is recorded with the flag `r_zero` and no fluorescence value, and is left off the plot; the run continues.

**Resolving a trigger with no reply in 500 ms.** The firmware answers every `G` it receives, with a measurement or with `NOT ENOUGH IN FIFO` followed by `Stop` (`PAM.cpp:682-695`). So silence means the bytes were delayed, lost, or the device is gone. There is no data to justify a fixed miss count, so the host asks the device instead. It sends `T`, which always prints a temperature line carrying the device clock (`PAM.cpp:655-661`). The firmware handles its input in batches (`PAM.cpp:640-667`), and the serial link keeps byte order, so there are exactly three cases:

1. The `G` reached the firmware in an earlier batch than the `T`. Its measurement is printed before the temperature line. A measurement that arrives before the temperature line is therefore this trigger's reply: it is recorded, flagged `late`.
2. The `G` and the `T` arrived in the same batch. The firmware prints the temperature first (the `T` branch prints inside the read loop) and measures after the batch, within about 101 ms (`PAM.cpp:679-716`). So after the temperature line arrives, the host keeps reading for a further 250 ms. A measurement whose device time is at most 200 ms after the temperature line's device time is this trigger's reply: it is recorded, flagged `late`.
3. The `G` was lost. Nothing else arrives. The reading is recorded as `missed` and the run continues.

The next `G` goes out only after that 250 ms window, so its reply is measured at least 250 ms after the temperature line by the device clock. The 200 ms boundary sits between the two cases with about 50 ms of margin on each side. As a final guard, any later measurement whose device time is not greater than the last recorded one, or that is not more than 200 ms after the last temperature line that resolved a miss, is logged as `stale` and never recorded.

No temperature line within the liveness timeout means the run ends with reason `no_response`. The timeout is 2.5 s, provisional until the lab capture measures it. The temperature driver polls the sensor up to 100 times with `delay(20)` before giving up (`mlx_dev.cpp:48-59`, `mlx_dev.h:205`), so a live device can take about 2 s to answer when the sensor is not ready. The answer only proves the device is alive; its temperature value is not used. The lab capture should report real read times from the `d:` field.

The schedule is a lower bound. When a reply takes longer than the step interval (protocols use intervals down to 5 ms), the next `G` goes out once the reply arrives, and the recorded device time shows the real spacing. Protocol duration estimates in the dialog say "at least".

### LED pulser contract

Facts from the client notebook: it sends `DAC,<ch>,<0-4094>,`, `LED_ON,<ch>,` and `LED_OFF,<ch>,` (channel 2 blue, 4 red, 0 all), each followed by two newlines, and waits for a line containing `Done` (notebook cell 3; the two newlines were measured by running the notebook's functions against a capture port). It is an ESP32-S3 on native USB (`303A:1001`). Unknown: whether the pulser really answers `Done` (the notebook ignores the result of on and off, and no pulser reply was ever saved), whether `Done` ends with a newline, what it prints at startup, and whether it keeps its settings across a reset.

Because the notebook is the only host known to have driven this pulser, the session matches the notebook wherever the two differ, and is more tolerant everywhere else:

1. Opens the port with the notebook's settings (`dsrdtr=True, rtscts=False`), so the control lines behave as they did for the client. On the ESP32-S3 USB Serial/JTAG, asserting RTS while DTR is low resets the chip, which is the sequence [`esptool` v4.8.1 `reset.py`](https://github.com/espressif/esptool/blob/v4.8.1/esptool/reset.py) uses on purpose. Whether the notebook settings ever produce it on Windows is unknown, so startup tolerates a reset.
2. Sends every command as the notebook does: the command text, then `\n\n`.
3. **Startup.** Waits 1 s after opening (the notebook sends its first pulser command seconds after opening) and logs whatever arrives. Then up to 5 attempts, each: discard and log buffered input, send `LED_OFF,0,`, wait 1 s for `Done`. After the first `Done`, the session reads for a further 500 ms and discards anything that arrives, so an acknowledgment of an earlier attempt cannot confirm a later command. If the port raises during startup (a re-enumeration after a reset), the session waits 1 s and reopens it, within the same 5 attempts.
4. **Confirmation.** Before each command the session discards and logs anything buffered. The command is confirmed when `Done` appears in the bytes received after it was written, with or without a line ending. Non-ASCII bytes are ignored, as the notebook does. During a run, commands are never retried: one acknowledgment cannot be told from another, so a retry could confirm a command the pulser never ran.
5. **Failure during a run is terminal.** A command not confirmed within 1 s, or a port error, ends the run with reason `pulser_no_reply` or `pulser_lost`. A pulser that reset may have lost both channels' levels and on/off states, so the readings after it could not be labeled with the light that was really on. The session then sends `LED_OFF,0,` once if the port still works, and records it as requested, not confirmed. The message names the pulser, the port, the command and what came back: "The LED pulser on COM3 did not confirm `DAC,4,400` within 1 s (received: nothing)."
6. On close, sends `LED_OFF,0,` and waits up to 1 s.

**Light test (AC15).** A "Test external lights" button runs the startup sequence, then for each of channels 4 and 2: `DAC,<ch>,40`, `LED_ON,<ch>`, 1 s, `LED_OFF,<ch>`. The intensity 40 is in the notebook's "<50 no limit" exposure band (notebook cell 6). The dialog shows each command, its result, and the raw bytes received, and the full exchange goes into a transcript file. A `Done` proves only that the pulser answered. It cannot tell a dark LED from a wrong channel or a missing cable, so whether the lights work is decided by a person watching them (Q34).

### Offset measurement

The offset is the signal the Ambit reads with nothing fluorescent in front of it. The plot and the `fluorescence` column use `(S - offset) / R`, so a wrong offset skews every reading of the run. Facts from the notebook: cell 8 defines `signal_offset_protocol = [['M', 50, .1, 0]]` with the comment "Put no chlorophyll, measure the baseline, and substract if from latter measurements"; cell 14 prints `data['S'].mean()`; cell 13 then hard-codes `OFFSET = 815.52`. What the lab physically puts in front of the Ambit for the blank, and how long an offset stays valid, are unknown until the client confirms.

**Flow.** "Measure offset" sits next to the offset field.

1. The dialog checks that an Ambit port is selected, then asks: "Put the blank (no chlorophyll) in front of the Ambit, then click OK." Cancel does nothing and opens no port.
2. A worker runs `OFFSET_PROTOCOL = [["M", 50, 0.1, 0]]`, the notebook's protocol, held in code so it does not depend on the protocol files being shipped. A test keeps it equal to `protocols/signal_offset_protocol.json`. It goes through `run_protocol` with offset 0, so wake, warnings, late and missed replies, stop and close behave exactly as in a run. The pulser is not used (D7).
3. The readings are saved as a normal file family named `ambit_offset_<YYYYMMDD-HHMMSS>.csv` in the dialog's default folder, with no save dialog.
4. On `completed` with at least one recorded `S`, the offset is the mean of the recorded `S` values; missed rows are skipped. The field is filled with it to two decimals, and the status line reads, for example, "Offset 815.52 from 50 readings (standard deviation 11.8, range 790 to 842). Saved to ...". Missed readings are counted in the message. The metadata of the offset run gains `offset_result` with the same numbers.
5. Any other outcome leaves the field unchanged and shows the run's message, as a failed run does. So does a stop that arrives after the last reading, while the run is ending.

No minimum reading count or maximum spread is enforced: there is no lab data to set one, so the numbers are shown and the researcher judges them.

**Provenance.** The next run's metadata gets `offset_source`: `{"type": "measured", "csv": ..., "readings": n, "std": ...}` after the button, `{"type": "baseline_csv", "csv": ...}` after "Calculate offset from baseline CSV", or `{"type": "entered"}` once the user types in the field. The offset run itself records `{"type": "none", "reason": "offset measurement"}`, since it runs with offset 0.

### Ports, files and errors

- **Ports.** The dialog lists each `comports()` device path once. Labels show role and serial number: `Ambit (SER 554C028876) - COM4`, `LED pulser - COM3`, or the description for anything else. The path is stored in `itemData`. The last-used Ambit and pulser are remembered by USB serial number while the dialog is open, so a renumbered COM port is still preselected when the list is refreshed. The memory is not saved between app sessions.
- **Files.** The default name is `ambit_<YYYYMMDD-HHMMSS>.csv`. Choosing an existing file and confirming "Replace" replaces the whole family: the CSV, `.metadata.json`, `.serial.jsonl` and `.notebook.csv`. A sidecar the new run does not write (the notebook CSV when export is off) is deleted, so an old export is never mistaken for the new run.
- **Durability.** Rows and transcript records are flushed to the operating system as they arrive, so they survive the app being killed or crashing. Surviving a power cut is best effort: the app does not `fsync`. Metadata is written at start with `status: running`, and every rewrite goes to a temporary file in the same folder that then replaces the old one (`os.replace`), so a failed rewrite leaves the previous valid record.
- **Errors.** One message per failure, naming the device, port and cause. When cleanup also fails, the original cause stays first and the cleanup failure is appended. A failure to write a file never skips a device cleanup step, and the message reaches the dialog even when the metadata cannot be written.

### Interruptions and recovery

The current code handles one case: closing either window calls `shutdown()`, which stops the run without asking and then waits for the worker with no time limit (`ambit_ui.py:324-345`, `module2.py:195-203`). Everything else below is unhandled today.

Three rules cover every case. **Data is kept as it arrives:** rows and transcript records are flushed per line, and the metadata says `running` until the run ends. **Every start assumes the last run died badly:** it turns the pulser LEDs off and ends any Ambit run still in progress before doing anything else. **One cancellation event reaches every wait:** the worker reads the ports in chunks of at most 50 ms and checks the event between chunks, in startup, triggers, liveness checks, protocol waits, the light test and cleanup alike. While the protocol waits (`W` steps and the gaps between triggers), the worker keeps reading the Ambit, so a `Stop`, `Exit` or `BOOT` ends the run before the next step runs, and it sends the `T` keep-alive every 20 s.

**Closing within 5 s.** After a confirmed close, the dialog sets the event and waits for the worker's `finished` signal in a local event loop with a 5 s timer, so the window stays responsive. The stop path is bounded: pulser `LED_OFF,0,` and up to 1 s for `Done`; Ambit `A0`, `E` and up to 1 s for `Stop`; closing ports; writing metadata. The LEDs go off first because closing a USB serial port is an operating system call the app cannot bound: on the Windows test VM each close took about 5 s. If the timer expires, the window closes, but the thread and worker objects stay referenced by the application until `finished`, so Qt never destroys a running thread. When Module 2 quits, it waits up to 30 s more for such a run to finish, so the run still turns the LEDs off and records how it ended; the process may outlive its window by that long. `stop()` returns the list of cleanup failures, which go into the metadata and the message.

| Interruption | What happens to the devices without the host | Host behavior |
| --- | --- | --- |
| User closes the Ambit window | n/a | Confirm (D2). On Yes, the clean stop path runs, with a 5 s limit, then the window closes. |
| User presses Esc | n/a | Same as closing. Today Esc hides the dialog without `closeEvent`, so the run would continue invisibly (inference from `QDialog.reject`). |
| User closes Module 2 | n/a | Same confirm. On Yes, stop with a 5 s limit and close the window. The process exits once the run has stopped, or after 30 s more even if a device did not answer. |
| App crashes, is killed, or the PC loses power | The Ambit ends its own run 30 s after the last `G` and turns its light off (`PAM.cpp:631-635,732-733`). The pulser keeps its LEDs on (inference; no firmware). | Nothing can run. The rows so far are on disk and the metadata still says `running`, which marks the run as interrupted. The next start cleans up the devices. |
| Ambit USB cable pulled, or the PC sleeps | Same as a crash. | pyserial raises on the next read or write. The run ends with reason `port_lost`; the pulser LEDs are turned off if the pulser is still reachable. |
| Pulser cable pulled, or the pulser resets, during a run | Unknown light state. | The run ends with reason `pulser_lost` (pulser contract step 5). The Ambit is stopped normally. |
| Port cannot be opened (held by another program such as the notebook, or access denied) | n/a | Start fails with "Could not open COM4: it may be in use by another program, such as the notebook, or not accessible. Close other serial tools and try again." |
| CSV, transcript or metadata cannot be written (disk full, drive removed, file locked) | n/a | Stop the devices first, then report. The rows already written stay. |
| Next start after any of the above | The Ambit may still be in a run for up to 30 s. | Startup phase 1 wakes the device and sends `E`. In a run it ends the run (`Stop`, `Exit`); in command mode it gets `BAD COMMAND` (`do_command.h:438-439`), which is harmless. The pulser gets `LED_OFF,0,` at startup, as before. |

The stop path never raises and never waits without a limit. Each step (actinic off, `E`, LED off, close ports, finalize metadata) runs even if an earlier step failed, and each failure is appended to the message. A transcript write that fails is reported but never prevents the serial write it describes.

### Modules and interfaces

```python
class SerialLike(Protocol):
    def read(self, size: int = 1) -> bytes: ...
    def write(self, data: bytes) -> int: ...
    @property
    def in_waiting(self) -> int: ...
    dtr: bool
    rts: bool
    def close(self) -> None: ...

# ambit_protocol.py: pure, no I/O
def classify(line: bytes) -> Event: ...   # Measurement | Temperature | ExtraFifo | ShortRead | Stopped | Exited | Booted | Unknown

# ambit_session.py; `cancel` is the one cancellation event (raises Cancelled when set)
class AmbitSession:
    def __init__(self, port: SerialLike, clock: Clock, log: Transcript, port_name: str,
                 cancel: threading.Event): ...
    def start(self) -> FirmwareInfo: ...          # phases 1-3; raises DeviceError
    def trigger(self) -> Reading | Missed | RunEnded: ...  # resolves the trigger fully
    def set_actinic(self, level: int) -> None: ...
    def wait(self, seconds: float) -> RunEnded | None: ...  # reads input, T every 20 s
    def stop(self) -> list[str]: ...              # A0, E, wait for Stop; never raises

class PulserSession:
    def start(self) -> None: ...                  # open, settle, LED_OFF,0 with retries
    def command(self, text: str) -> None: ...     # one try; raises DeviceError
    def close(self) -> list[str]: ...             # LED_OFF,0, close; never raises

class DeviceError(Exception):
    device: Literal["Ambit", "LED pulser"]
    port: str
    reason: str                                   # stable code, e.g. "no_hello_reply"
```

Caller usage, including the failure path:

```python
result = ambit.trigger()
match result:
    case Reading():
        writer.add(result)
    case Missed():
        writer.add_missing(result)  # trigger() already confirmed the device answers T
    case RunEnded(reason=reason):   # includes no_response and port_lost
        end(reason=reason)          # data kept; message names the Ambit
```

Test seams: `SerialLike` and `Clock`. Production passes pyserial and `time.monotonic`; tests pass the simulator on a virtual clock, so a 60 s protocol runs in milliseconds.

### Simulator

`apps/legacy/tools/ambit_sim/`, Python, no dependencies beyond pyserial. Not bundled into the Windows build.

- **Models.** `AmbitModel` and `PulserModel` are deterministic state machines: `feed(bytes, now)` and `read_ready(now)` exchange timed bytes. Each Ambit rule carries a comment citing the firmware line it reproduces, including batch handling (`PAM.cpp:640-667`), so a `G` and a `T` in one batch print the temperature first. Three variants: `hjc-0.0.4` (glued `Extra`, signed F/B), `hjc-0.0.5` (sleeps, `[E]` lines, unsigned F/B) and `jii-1.4` (never sleeps on text, glued `Extra`, `FW:` in `hello`).
- **Sample.** The Ambit model holds a `sample`, `leaf` or `blank`. A blank reads only the dark signal, about 815 counts (the notebook's `OFFSET`), so an offset measurement gives a realistic value. The model records every `S` it prints, as the oracle.
- **Faults.** Configurable per run: random per-write transit jitter (seeded); a reply held back before it reaches the host; `[E] Extra` at reading k; `NOT ENOUGH IN FIFO` at reading k; `R:0` at reading k; reboot at time t; reply delay at reading k; a trigger delayed in transit (so it shares a batch with the next byte); dropped trigger; slow temperature read; asleep at start; dropped wake characters; idle `0x85` bytes; unknown lines; device silent from time t; left mid-run by a previous host. Pulser: `Done` with or without a line ending, required framing (`\n\n` or `\n`), silent for t after open, port lost from time t, delayed acknowledgment.
- **Transports.** `SimSerial` implements `SerialLike` over a model. On the virtual clock, tests run a 60 s protocol in milliseconds. On the real clock, `tools/ambit_sim/demo.py` passes the simulated ports to the real dialog through its `open_port`, `clock` and `comports` constructor arguments, for manual checks and demos. Production code paths never import the simulator.
- **Recorded fixture.** The notebook's saved output (cell 13) is checked in as bytes and fed to the host parser, an oracle that does not come from the simulator.

A TCP transport and a general transcript replayer are deferred until a lab capture exists to replay.

Validity risk: the simulator and the host come from the same reading of the firmware, so a shared misreading would pass both. Mitigations: each rule cites a line a reviewer can check; Q-scenarios take expected results from the firmware source or the notebook transcript, not from the simulator; the notebook fixture and, later, lab transcripts are independent oracles. Simulator tests are host-contract checks, not proof of device behavior.

## QA and verification

Expected results come first; the Q15 results are recorded below because they gate the start of implementation. Expected results come from the cited source, not from the simulator. Acceptor for all: David.

| ID | Setup | Action | Expected | Oracle |
| --- | --- | --- | --- | --- |
| Q1 | Sim emits `[E] Extra 4 byte in FIFO` before reading 9 of 15 | Run a 15-reading protocol | 15 rows; row 9 flagged `extra_fifo:4`; status `completed` | `PAM.cpp:697-716`; notebook cell 13 |
| Q2 | Sim answers `T` keep-alives during a run | Run with a 45 s wait | No row has `o:` fields; row count equals triggers | `PAM.cpp:655-661` |
| Q3 | Sim inserts idle `0x85` bytes, a `BAD COMMAND` line and garbage lines during a run | Run | Rows unaffected; each extra line in the transcript as `unknown_line` | `ambit-1.ino:103,144` |
| Q4 | Sim emits `NOT ENOUGH IN FIFO` at reading 5 | Run | 4 rows kept; status `device_ended`, reason `sensor_short_read`; message names the Ambit | `PAM.cpp:692-695,735` |
| Q5 | Sim reboots mid-run | Run | Rows so far kept; reason `device_restarted` | `ambit-1.ino:73-74` |
| Q6 | Sim asleep; drops the wake characters; random write jitter up to 30 ms, six seeds | Start | `hello` reply received on attempt 1 | ESP-IDF sleep docs; `ambit-1.ino:91,127` |
| Q7 | Sim boots during startup | Start | Succeeds after `0x85` | `ambit-1.ino:73,103` |
| Q8 | Sim delays reply 3 by 700 ms | Run 10 readings | Reply 3 is recorded as reading 3 flagged `late`, with reading 3's light settings; readings 4 to 10 each match their own trigger; run completes | Firmware batch order (`PAM.cpp:640-716`); host contract (AC6) |
| Q9 | Protocol with a 40 s wait | Run on virtual clock | Run completes; without keep-alive the sim ends it at 30 s | `PAM.cpp:631-635` |
| Q10 | Pulser sim resets after open: port raises once, then silent 1.5 s | Run `red_actinic_test.json` | Startup reopens, confirms `LED_OFF,0,`, run completes | Pulser contract step 3 |
| Q11 | Pulser sim never answers | Run | Error names "LED pulser" and its port | AC8 |
| Q12 | CSV, metadata, transcript and notebook CSV already exist | Start with the same path, Replace confirmed, export off | CSV, metadata and transcript replaced; the old notebook CSV deleted; no `FileExistsError` | `ambit_controller.py:259-261` |
| Q13 | `comports()` stub returns COM4 twice plus COM3 | Open dialog | Three items become two, labeled with role and serial | AC10 |
| Q14 | Any Q1 to Q9 run | Inspect output | Transcript has every byte in both directions with timestamps | AC11 |
| Q15 | Current `main` host code | Run Q1, Q2, Q3, Q4, Q6, Q8, Q9, Q12 and Q25 against it | Each fails | Proves the findings are real bugs |
| Q16 | Sim as hjc 0.0.5, JII v1.4.0 (`FW:1.4.0`), and an unrecognized `NEW ... Ready` reply | Start | Metadata `firmware` is `hjc (0.0.x, build unknown)`, `1.4.0`, and `unknown` | `do_command.h:70-75`; `J src/do_command.h:101-111` |
| Q17 | Sim as JII, glued `Extra 4 byte in FIFOT:...` at reading 9 | Run 15 readings | 15 rows; row 9 flagged | `J src/PAM.cpp:2312-2315` |
| Q18 | Sim drops trigger 4, then stops answering entirely from reading 8 | Run | Trigger 4: liveness check answered, row recorded `missed`, run continues. Reading 8: no temperature reply within 2.5 s, run ends `no_response`, rows kept | `PAM.cpp:655-661,682-695` |
| Q19 | Run in progress | Close the Ambit window; answer No, then repeat and answer Yes | No: run continues. Yes: devices get `A0`, `E`, `LED_OFF,0`; status `stopped_by_user`; window closes within 5 s | D2 |
| Q20 | Run in progress; sim set to ignore everything | Close Module 2, answer Yes | Window closes within 5 s; the process exits once cleanup ends; metadata says cleanup failed | Interruptions table |
| Q21 | Run in progress | Press Esc | Same confirm as Q19 | Interruptions table |
| Q22 | Sim left mid-run (host process killed) | Start a new run within 30 s | Host sends `E`, sees `Stop`, then starts normally | `PAM.cpp:645-647,735` |
| Q23 | Sim port raises `SerialException` mid-run | Run | Status `device_ended`, reason `port_lost`; rows kept; pulser `LED_OFF,0` sent | Interruptions table |
| Q24 | Port open raises "access denied" | Start | Message names the port and says it may be in use or not accessible | Interruptions table |
| Q25 | Pulser sim requires `\n\n` framing, answers `Done` with no line ending, and is silent for its first 1.5 s | Run `red_actinic_test.json`; press "Test external lights" | Run completes with red on then off; the test reports both channels answered and lists the raw replies | Notebook cell 3 (`_wait_for_line`, `_readline`) |
| Q26 | Sim sends one reading with `R:0` | Run | Row recorded with `flags` `r_zero` and no fluorescence; run completes | B4 |
| Q27 | hjc 0.0.4 sim prints `F:-12` (J v1.4 clamps F at 0) | Run with notebook export | Notebook CSV has `F` = -12 | B15 |
| Q28 | Sim delays trigger 5 in transit until the liveness `T` arrives, so both land in one batch | Run 10 readings with a light change after reading 5, then 10 readings at 0.05, 0.1 and 0.5 s intervals | The temperature line comes first; reading 5 is recorded `late` within the 250 ms window with reading 5's lights; reading 6 is the reply to trigger 6, also when trigger 6 goes out at once because reading 5 took longer than the interval | `PAM.cpp:640-716` |
| Q29 | Sim takes 2 s to answer `T` (sensor not ready) after a dropped trigger | Run | Liveness check succeeds; row `missed`; run continues | `mlx_dev.cpp:48-59` |
| Q30 | Sim reboots, or prints `Stop`, during a 10 s `W` step that is followed by an `A` step | Run | Run ends `device_restarted` or `device_stopped` before the `A` step; the pulser gets no light-on command | Interruptions rule 3 |
| Q31 | CSV write, transcript write and metadata replacement each fail once, in separate runs | Run | Devices still get `A0`, `E`, `LED_OFF,0,`; the dialog shows the failure; an earlier valid metadata file is still readable | Ports, files and errors |
| Q32 | Run in a subprocess on the simulator; kill it after 5 readings | Start a new run in a fresh process | The first CSV has its flushed rows and metadata `running`; the new run ends the orphaned simulated run and starts | Interruptions table |
| Q33 | Notebook cell 13 output, checked in as bytes | Feed it to the host parser | 15 measurements, one flagged `extra_fifo:4` (the reading at `T:40558`), one `Stop` | Notebook cell 13 |
| Q35 | Sim misses trigger 5, then delivers its reply 450 ms late, after trigger 6 was sent | Run 10 readings | Row 5 `missed`; row 6 has trigger 6's device time; the late line is logged `stale` | Stale guard ([Run states](#run-states)) |
| Q36 | Sim with a blank sample | Click "Measure offset", answer OK | Field shows the mean of the `S` values the sim printed, to two decimals; the offset CSV, metadata (`offset_result`) and transcript exist | Notebook cells 8 and 14 |
| Q37 | Any | Click "Measure offset" and answer Cancel; click it with no Ambit port | No port opened, field unchanged | AC16 |
| Q38 | Sim prints `NOT ENOUGH IN FIFO` at reading 10 of the offset run | Measure | Field unchanged; the message names the Ambit; the rows so far are kept | AC16, AC4 |
| Q39 | Sim drops trigger 7 and prints `[E] Extra` before reading 20 | Measure | Completes; offset is the mean of the 49 recorded `S` values; message says 1 missed | AC16, AC1, AC6 |
| Q40 | Offset measured, then a run started; then the field edited and another run started | Inspect both runs' metadata | First: `offset_source.type` `measured` with the offset CSV; second: `entered` | AC16 |
| Q41 | Offset measurement in progress | Close the window, answer Yes | Same as Q19: stops within 5 s; field unchanged | AC14, AC16 |
| Q42 | App CSV with one `missed` row | "Calculate offset from baseline CSV" | Mean of the recorded `S` values; the count excludes the missed row | B18 |
| Q43 | Run in progress with a light on; closing a port takes seconds | Close Module 2, answer Yes | LEDs are off before any port closes; metadata says `stopped_by_user`; the process exits after the stop | AC14 |
| Q34 | Lab unit and pulser, with a person watching | Press "Test external lights", then run one external-light protocol | The person confirms red and blue light up and go dark; the transcript is saved | Lab acceptance (human) |

### Q15 results

Run on 2026-12-09 against the host code at `a22b7734`, using the same simulator scenarios as the new tests.

| Scenario | Old code | Failure seen |
| --- | --- | --- |
| Q1 | Fails | `Unexpected Ambit measurement: '[E] Extra 4 byte in FIFO'` after 8 rows |
| Q2 | Fails | The watchdog ends the run during the 45 s wait; the app aborts on the `Stop` line and cleanup times out |
| Q3 | Fails | `Unexpected Ambit measurement: 'BAD COMMAND'` after 2 rows |
| Q4 | Fails | `Unexpected Ambit measurement: '[E] NOT ENOUGH IN FIFO'`; no end reason in the metadata |
| Q6 | Fails | `Timed out waiting for an Ambit response` at `hello`; the wake bytes were lost |
| Q8 | Fails | Times out on the 700 ms reply, so the run ends before a misattributed row can be written |
| Q9 | Fails | Same watchdog failure as Q2, during the 40 s wait |
| Q12 | Fails | `FileExistsError: Metadata file already exists`; the old files are left as they were |
| Q25 | Fails | The first `LED_OFF,0,` times out during the pulser's 1.5 s silence, and the error names the Ambit |

Controls on the same harness (a clean run, a 20 s wait, and Q25 without the 1.5 s silence) pass on the old code, so the failures come from the bugs and not from the harness. Seven mutants of the new host code each make the tests that cover them fail: no keep-alive, no liveness check, no late attribution, no stale guard, no phase-1 `E`, flags ignored, and no wake before `hello`.

Keep-alive fix found while testing: `wait()` compared `now - last_poke >= 20` in floating point, which never held on the virtual clock and looped forever. It now computes the next poke time once and compares against it (Q9).

User acceptance: a researcher runs `protocol_1.json` and one external-light protocol on the lab unit, with the transcript saved for replay. That run is the lab capture already planned. Q34 is part of that visit.

Bug coverage. Every bug has at least one scenario, and the regression scenarios in Q15 fail on the current code.

| Bug | Criteria | Scenarios |
| --- | --- | --- |
| B1 | AC1, AC13 | Q1, Q17, Q33 |
| B2, B3 | AC6 | Q8, Q18, Q28, Q29, Q35 |
| B4 | AC4 | Q26 |
| B5 | AC5 | Q6, Q7 |
| B6 | AC13 | Q16 |
| B7 | AC7 | Q9, Q30 |
| B8 | AC9 | Q12 |
| B9, B10, B11 | AC8, AC15 | Q10, Q11, Q25, Q34 |
| B12 | AC10 | Q13 |
| B13 | AC14 | Q19, Q20, Q21, Q43 |
| B14 | AC14 | Q22, Q32 |
| B15 | AC13 | Q27 |
| B16 | AC12 | Q15, plus the CI run listing the new tests |
| B17 | AC16 | Q36 to Q41 |
| B18 | AC17 | Q42 |

## Reliability objectives

| Outcome | Measurement | Target | Status |
| --- | --- | --- | --- |
| Run completes despite recoverable warnings | Simulator runs with injected `[E] Extra` | 100% | Proposed |
| Startup succeeds | Simulator starts from asleep, booting and awake states | 100% within 3 attempts | Proposed |
| Startup succeeds on the lab unit | Lab starts, from transcripts | Baseline unknown | To be measured in the lab capture |
| Readings recorded per trigger on the lab unit | Rows divided by triggers, per run | Baseline unknown | To be measured in the lab capture |

No targets are proposed for the lab until the capture gives a baseline.

## Observability

Each run writes `<csv>.serial.jsonl`: one record per read or write, plus session events. The same format feeds the simulator's replay. Illustrative records:

```json
{"t_ms": 1042.6, "dev": "ambit", "dir": "rx", "hex": "5b455d2045787472612034206279746520696e204649464f0a"}
{"t_ms": 1043.1, "dev": "ambit", "event": "extra_fifo", "bytes": 4}
{"t_ms": 30120.0, "dev": "ambit", "event": "run_ended", "reason": "sensor_short_read", "rows": 4}
```

| Field | Contract |
| --- | --- |
| `t_ms` | Host monotonic milliseconds since the transcript file was created, just before the ports open |
| `dev` | `ambit` or `pulser` |
| `dir` | `rx` or `tx`, with raw bytes in `hex` |
| `event` | Stable code: `wake_attempt`, `hello`, `firmware`, `extra_fifo`, `late`, `stale`, `missed`, `liveness`, `unknown_line`, `pulser_ack`, `run_ended` |

The metadata JSON summarizes `status`, `end_reason`, `firmware`, `rows`, `flagged`, `missed` and `late`. Transcripts contain no personal data; they stay on the lab machine with the CSV.

## Approval

| Revision | Who | Record | Scope |
| --- | --- | --- | --- |
| 0.1 | David | Chat, 2026-12-09: "The rest of your recommendations are good" | D1, D3, D4, D5 as recommended. D2 replaced by the close confirmation. |
| 0.2 | David | Chat, 2026-12-09: "this engineering spec looks good to me" | Implementation, after the review findings are fixed. D2 was not answered separately; it follows the recommendation. |
| 0.3 | Independent review (notes kept outside the repo) | Two blockers, nine should-fix items, two nits; all adopted in 0.3: trigger resolution by firmware batch order and device time, pulser loss ends the run, notebook framing, acknowledgment boundaries, bounded close, startup phases, 2.5 s liveness timeout, durability scope, notebook export, `Exit` and waits, QA mapping. TCP transport and replay deferred, as recommended. | Satisfies the condition on 0.2 |
| 0.4 | David | Not separately approved | Records the implementation of 0.3 and the Q15 results; no change of contract. |
| 0.5 | David | Chat, 2026-12-09: "Okay, I'm aligned. Go ahead and take care of all of it." | One-button offset (D6, D7, AC16, AC17), built locally with tests and a demo. D6 is provisional until the client confirms the blank. |
| 0.6 | David | Chat, 2026-12-09: "Keep it up to test the next prerelease make the fixes" | Fixes the Windows test finding: closing Module 2 mid-run left the red LED on and the metadata at `running`. |

Residual risks accepted with this revision: a stale pulser `Done` could arrive more than 500 ms after the startup acknowledgment it belongs to (no data bounds the pulser's reply time); the pulser's behavior is inferred from the notebook alone, and the simulator shares the host's reading of the firmware until lab transcripts replay against it.
