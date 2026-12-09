# Ambit firmware: version detection and serial-protocol differences

Sources (read-only):
- `H` = [hjc2023/ambit](https://github.com/hjc2023/ambit) at `64b3bf7`. Root-level files.
- `J` = [Jan-IngenHousz-Institute/ambit](https://github.com/Jan-IngenHousz-Institute/ambit) at `18ebf07`. It contains the full hjc history back to `2e1f156` (2025-01-22, shallow boundary), so all hjc history below was read from `J`'s object store with `git show <commit>:<path>`. Files live under `src/` from `ec99a27` / `33fbfbd` onward.

Tags: **documented** = read in the code or docs; **inferred** = reasoning from the code; **not found** = searched, absent.

## 0. Lineages and version map

| Lineage | Commits | Version macro / string | Notes |
|---|---|---|---|
| hjc v1 | `2e1f156` (2025-01-22) … `64b3bf7` (2026-06-03) | `MAJOR/MINOR/BATCH_VERSION` in `nvs1.h`: none before `d605097`, then 0.0.1 (`d605097`, 2025-03-04), 0.0.2 (`3a325d5`), 0.0.3 (`f845633`), 0.0.4 (`279de50`), 0.0.5 (`2626fad`, 2026-03-14), 0.0.6 (`6d93534`, 2026-05-21), 0.0.7 (`bd45356`, `64b3bf7`) | documented (scripted extraction from each commit's `nvs1.h`). `H nvs1.h:6-8` = 0.0.7 |
| Ludo-lab private snapshot (separate root) | `33fbfbd` … `4919aa3` (2026-06-17..19) | 0.0.6 in `nvs1.h`; "0.0.3" literal in cloud frontend | Two build envs: `ambyte` (legacy text + binary) and `cloud` (default env, openJII JSON only). `J git show 4919aa3:platformio.ini` L10 `default_envs = cloud`, L33-45. documented |
| JII single-image | `d5e9393` (2026-08-04) → public `ec99a27`/`c81c928` (v1.1.2) … `18ebf07` (v1.4.0) | `AMBIT_FW_VERSION` build-injected semver (`J tools/version.py:35-48`, fallback `"0.0.0-dev"` `J src/nvs1.h:10-12`) | tags: v1.1.2=`c81c928`, v1.1.3=`a503345`, v1.1.4=`56c9174`, v1.2.0=`15f140b`, v1.3.0=`7c3395b`, v1.4.0=`18ebf07` (documented, `git tag`/`rev-list`) |

`ORIGIN.md:8-12` (J): the continuation snapshot is based on upstream `64b3bf7` and imports the private JII tree `bebd67b`; private commits are not grafted. documented. Private builds never published could exist with other formats: not found / unknowable from these repos.

## 1. Version identification over serial

### 1a. `hello` reply per version (documented)
| Version | Exact reply | Citation |
|---|---|---|
| hjc all commits `2e1f156`..`64b3bf7` | `NEW Name Here Ready\r\n` (`Serial.print("NEW Name Here"); Serial.println(" Ready");`) | `H do_command.h:70-75` |
| Ludo `ambyte` env (`33fbfbd`..`4919aa3`) | same `NEW Name Here Ready` | scripted extraction of `src/do_command.h` at `33fbfbd` |
| Ludo `cloud` env | LINE-mode JSON `{"device":"Ambit","version":"0.0.3","name":"<name>"}` | `J git show 4919aa3:src/frontend_cloud.cpp` L26-30, L180-188; LINE serializer `lib/openjii_proto/openjii_proto.cpp@4919aa3` L77, L147-167 |
| JII `d5e9393`+ (all public tags v1.1.2..v1.4.0) | `NEW <ambit_name> Ready FW:<AMBIT_FW_VERSION>` e.g. `NEW AmbitV003 Ready FW:1.4.0` | `J src/do_command.h:101-111`; `J README.md:144-150` |

Consequence (inferred): the current host check `"NEW Name" in line` **fails on every JII release** unless the NVS name happens to start with "Name"; default name is `AmbitV003` (`J src/nvs1.h:29`). Match `"NEW "` and `"Ready"` instead (JII comment `do_command.h:103-105` says those are the sentinels). Any line containing `FW:` identifies JII; its absence plus `NEW Name Here Ready` identifies hjc or Ludo-ambyte.

### 1b. Other version sources
1. **Boot banner** (printed in `setup()` on every reset): `BOOT`, `esp_timer_get_time()` value, `Metadata: ...`, `Calibration: Name:%s ...` (3 lines), `MLX: ...`, `FW: MAC:%012llx\tSize:%d\tDate:%s`, `FW: %d.%d.%d`. hjc: `H ambit-1.ino:72-75,100`, `H nvs1.cpp:92-116` (documented). The `FW:` lines exist from `d605097` (2025-03-04) onward (documented, scripted). JII keeps the same lines (`J src/nvs1.cpp:329-348`, `J src/ambit-1.ino:91-95,124`). `Date` is `__DATE__` (`H nvs1.cpp:15`) and `Size` the sketch size, so they separate builds that share a version (e.g. `bd45356` vs `64b3bf7`, both 0.0.7) (inferred). Ludo cloud env prints `[init] boot (cloud)` … `[init] Ready (cloud)` instead (`frontend_cloud.cpp@4919aa3` L161, L191). To get the banner you must reset the board. JII README:349-351 says the USB bridge's DTR/RTS toggling on port open "can reset the board" (documented); the JII demo notebook explicitly sleeps 0.7 s "let the device finish (re)booting" and flushes "the boot-log" (`J 260605_amBIT_DEMO.ipynb` cell 1 L13-17, file line ~31). Whether the lab's CH9102 board auto-resets: not determinable from the repos.
2. **Binary command 33 subtype 2 (firmware-info struct)**: host sends `A0 21 02 00 00 00 00 00 00` (9 bytes, one write) → device sends `A1` + 48-byte `ambit_FW_info_t` + `F0`. hjc: `H run_esp.cpp:10-12,29-50,176-189`; struct `H nvs1.h:30-40` (Major,Minor,Batch u8; Size u32; MAC u64; FW_date[12]; reserved[12]; Checksum u8). 48 bytes is documented in `J tools/version.py:38` ("frozen 48-byte cmd 33/2 wire struct") and `J plans/MERGE_PLAN.md:146` ("fw_info ~48 B"). Offsets (Major@0, Minor@1, Batch@2, Size@4, MAC@8, FW_date@16, reserved@28, Checksum@40): inferred from RV32 alignment. JII puts `hw_rev` in reserved[0] (`J src/nvs1.h:211-216`). The `Checksum` is a bitwise AND, effectively 0 (`H nvs1.cpp:16`, inferred). Requirements (documented, `J plans/HW_CONFORMANCE.md:253-263`): send the 9 bytes as a single write (50 ms `readBytes` timeout), and the device must already be awake. Side effect on hjc: `CONNECTION_TYPE = AMBYTE` latches and the text path never clears it (`H run_esp.cpp:42`; bug acknowledged in `J` commit `1f7f062` message). That doesn't affect `ww` (external_trigger_run never reads it), but it does affect `arrun` (inferred).
3. **JSON `{"command":"INFO"}\n`** (JII ≥ `0e30079` = v1.3.0+): one line `{"status":"success","data":{"device_name":...,"device_type":"ambit","device_id":"<MAC>","firmware_version":"<semver>"}}`. `J src/frontend_json.cpp:47-54,243-256`, `J lib/openjii_proto/openjii_proto.cpp:197-246`. On v1.1.2..v1.2.0 the same probe gets the envelope form `{"device_name":"Ambit","device_version":"…","device_battery":0,"device_firmware":"…","sample":[{"protocol_id":"NaN","set":[]}]}7A1E3AA1` (`openjii_proto.cpp:204-206` describes that old behaviour, writer at L263-279). On hjc the text parser reads `{"command"` up to `:`, sees non-alnum first char and returns silently (`H do_command.h:43-46`, `H serial.cpp:28-77`), so you get **no reply** (inferred).
4. **`tttt`** (text): prints `sizeof(ambit_calibration_info_t)`. hjc 0.0.5–0.0.7 struct (`H nvs1.h:10-26`) = **136**; JII/Ludo add `tick_factor` (`J src/nvs1.h:43`) = **140**. Exists in hjc since `1109db2` (2025-03-10) and in all J commits (`H do_command.h:188-190`, `J src/do_command.h:258-260`). Sizes: inferred, consistent with MERGE_PLAN.md:146 "calibration ~136 B" and the 140-byte comment at `J src/nvs1.h:53-56`.
5. **Unknown text command** → `BAD COMMAND` (hjc `H do_command.h:438-440`; JII `J src/do_command.h:712`). Ludo cloud → `{"error":"unknown_command","path":"…"}` (`op_old` L153). Useful as a negative probe, for example `mlxee` exists only from `1c95772` (v1.4.0).
6. `AMBIT_BOOT_IDLE` = 133 (0x85) in all versions (`H config.h:6`, `J src/config.h`), so it is **not** a version signal. What differs is **when** it's sent (see §4).
7. Device name: `set_name` writes NVS (`H do_command.h:376-385`). It is visible only in the banner, in cmd 33/1, and (JII only) in `hello`/INFO. No device-ID command in hjc apart from cmd 33/2 MAC (documented).
8. Commands that print git hash or build info: not found (hjc). JII's full version string may be a `git describe` string for dev builds (`tools/version.py:20-35`).

### 1c. Safety of probe commands (documented from the handlers; "safe" = no LED, no NVS write, no reboot)
- Safe: `hello`, `tttt`, `{"command":"INFO"}` (JII; silent on hjc), unknown verb, `temp` (MLX read only, `H do_command.h:135-157`), `get_par`/`PAR` (AS7341 read, no LED: `H src/as7341/spec_meas.cpp:189-216`), binary 33/1, 33/2, 33/3 (with the hjc CONNECTION_TYPE caveat), `mlxee` (JII v1.4.0, EEPROM read).
- **Not safe**: `check` (fires actinic and ADPD LEDs: `H self_test.cpp:56-101,119-161,197-232`), `test`/`test1` (LEDs), `awake` (**infinite loop**, needs reset: `H do_command.h:279-288`), `mlx` (100 reads, harmless but slow), `clean_nvs`, `baseline,1`, `set_*`, `set_name`, binary 4/6/17/18/37 (NVS and/or LED), `reboot`, `a`/`aa`/`q`/`r`/`w`/`arrun*`/`ff`/`ww` (light).

## 2. Which firmware matches the lab transcript

Transcript: `T:40458,S:5689,R:367,F:932,B:1478` / `[E] Extra 4 byte in FIFO` on its own line / more `T:` / `Stop`.

`external_trigger_run` message formats by commit (documented, scripted extraction + diffs):

| Range | Extra | Not enough | T line |
|---|---|---|---|
| hjc `2e1f156`..`3a3b0a0` (≤0.0.4) | `printf("Extra %d byte in FIFO")` **no newline, no prefix** | `NOT ENOUGH IN FIFO` | `printf("T:%d,S:%d,R:%d,F:%d,B:%d\n", …, read_sun-65000, read_leaf-65000)` (signed) |
| **hjc `2626fad`..`64b3bf7` (0.0.5–0.0.7)** | `printf("[E] Extra %d byte in FIFO\n")` | `[E] NOT ENOUGH IN FIFO` | `Serial.print` chain, `read_sun - 65000` on `uint32_t` (unsigned) |
| Ludo `33fbfbd`..`4919aa3`, JII `d5e9393`..`2c5be42` (v1.1.2, v1.1.3) | no prefix, no newline | no prefix | signed `printf … -65000` |
| JII `540cd3f`+ (v1.1.4 … v1.4.0) | `printf("Extra %d byte in FIFO")` no newline (`J src/PAM.cpp:2312-2315`) | `NOT ENOUGH IN FIFO` (`J src/PAM.cpp:2307-2310`) | `printf("T:%d,S:%d,R:%d,F:%d,B:%d\n", …)` with `apply_adpd_calibration` (`J src/PAM.cpp:2317-2324`) |

The change happened in `2626fad` "005+checking" (2026-03-14): `git diff 3a3b0a0 2626fad -- PAM.cpp` adds the `[E]` prefix plus `\n` and switches to the print chain. hjc HEAD: `H PAM.cpp:692-716`.

**Conclusion:** the transcript matches only **hjc `2626fad`..`64b3bf7` (FW 0.0.5, 0.0.6 or 0.0.7; 2026-03-14..2026-06-03)**. Everything else would print `Extra 4 byte in FIFOT:…` glued onto the next T line. This is inferred from the formats; no other public commit prints `[E] Extra`. Between 0.0.5 and 0.0.7, `do_command.h`, `ambit-1.ino`, `serial.cpp` and `run_esp.cpp` are unchanged (diffstats `3a3b0a0..64b3bf7`). Only `self_test.cpp` (`check` output), PAR/spacer and MLX changed, so the **serial host protocol is identical across 0.0.5–0.0.7**. Use the banner `FW: 0.0.x` or cmd 33/2 to pinpoint the build.

Both hjc 0.0.5+ and the transcript print `Stop` then `Exit` (`H PAM.cpp:735`, `H do_command.h:78-85`). `Exit` exists in every commit from `b404235` (2025-01-23) and in JII HEAD (`J src/do_command.h:114-121`). F/B caveat for this range: `read_sun - 65000` is unsigned, so a raw value below 65000 prints as about 4.29e9, not a negative number (inferred from the types at `H PAM.cpp:612,714-716`). JII ≥v1.1.4 instead clamps at 0 (`J src/calibration_math.h:169-182`) and subtracts stored per-channel baselines (S/R too, when present) (`J src/nvs1.cpp:33-38`).

## 3. JII `ww` vs hjc

Documented by reading `J src/PAM.cpp:2198-2342` next to `H PAM.cpp:583-738`:
- Same: `Start`, then `Run`; `G` triggers one measurement; `E` ends the run; `A`+byte sets actinic with `delay(1)` before reading the value; `c1>3` turns the light on, otherwise off; `T` makes a temperature line `T:%d,o:%.3f,a:%.3f,d:%d` (exists since `974ae40`, 2025-01-31, also in hjc HEAD `H PAM.cpp:655-661`); 30 s watchdog reset only by `G`/`T`; unknown-byte counter `>200` (uint8, never reset within a run); `NOT ENOUGH` breaks the run and then prints `Stop`; `Exit` after `Stop`.
- Differs: no `[E]`, no newline after `Extra`; F/B/S/R calibrated (see §2).
- Text framing: JII command token also ends on `\n` from `0e30079` (v1.3.0) (`J src/ambit-1.ino:257-267`); hjc and JII ≤v1.2.0 end on `:`/`,` or 200 ms idle (`H ambit-1.ino:185`, `H serial.cpp:28-77`). Inferred consequence: on hjc, a `G` sent within 200 ms after `ww\n` gets glued into `wwG` → `BAD COMMAND`, so wait for `Run`.
- New in JII: first-byte router (>127 → binary, `{`/`[` → openJII JSON, else text) (`J src/ambit-1.ino:209-271`); host latch (§4); `esp_log_level_set(ESP_LOG_NONE)` (`J ambit-1.ino:97-100`) plus `CORE_DEBUG_LEVEL=0` (commit `1218d74`); JSON commands `hello, INFO, temp, get_par, PAR, set/get_currents, set/get_gains, arrun, arrunt` (`J src/frontend_json.cpp:243-256`); many text verbs (`arrunt*`, `t*` diagnostics, `set_baseline`, `set_spec_*`, `set_par_*`, `get_spec_cal`, `mlxee`) (`J src/do_command.h`, case list); binary cmd 35 and 33/4 (`a1ff230`, `9dd4553`).
- `MIGRATION_MAP.md`: an audit map of the sanitized private-history replay (`MIGRATION_MAP.md:1-25`). **Nothing about the serial protocol** (grep for serial/protocol/uart/hello/sleep found only table rows). `ORIGIN.md`: provenance only (see §0).
- hjc builds compile with `DebugLevel=none` (`H sketch.yaml:3`, `.vscode/arduino.json:2`), so `ESP_LOGx` text shouldn't appear on hjc either (documented config; the binary actually flashed is unknown).

## 4. Sleep and wake

**hjc (all of `2e1f156`..`64b3bf7`)**, `H ambit-1.ino`:
- Wake sources: UART0 with `uart_set_wakeup_threshold(UART_NUM_0, 3)` (L91-92), GPIO9/BOOT low (L47-55), timer 10 s (L105).
- Sleeps when no input for `sleep_threshod_ms`: 100 ms at boot (L21), 30 000 ms after any text command (L184), 1000 ms after a UART wake, 200 ms after other wakes (L136-142; cause `8` = UART, inferred from the IDF enum), 500 ms after a binary 0xAA wake (L167). Never sleeps inside `ww` (the run loop is a busy wait, `H PAM.cpp:629-637`).
- Writes **0x85** (`AMBIT_BOOT_IDLE`) once at the end of `setup()` (L103) and **after every wake** (L144). Idle steady state (inferred): a 0x85 byte about every 10.2 s (timer wake → 200 ms window → sleep).
- Byte 255 at the head of the input is read and discarded silently (L126-128). Any other byte >127 enters the binary path: `serial_read_until(170,160,222,50)` **echoes** non-matching bytes back (bytes >127 as decimal ASCII, ≤127 raw) for up to 50 ms, then writes 0x80 (`H ambit-1.ino:159-181`, `H data_utils.cpp:10-40`). A wake of 0xAA calls `flush_serial` (echoes the same way, `H data_utils.cpp:42-63`), then writes 0x80.
- Bytes lost on wake: **documented** by ESP-IDF (v5.1/v5.3 ESP32-C3 Sleep Modes, "UART Wakeup (Light-sleep Only)", fetched 2026-12-09): "the character which triggers wakeup (and any characters before it) will not be received by the UART after wakeup… the external device typically needs to send an extra character…". hjc builds on arduino-esp32 3.1.0 (`H sketch.yaml:5`, IDF 5.3: inferred). In-repo confirmation: `J src/ambit-1.ino:144-145` "UART sleep-wake (threshold 3 edges) eats in-flight bytes"; `J plans/HW_CONFORMANCE.md:261-263` "the UART wake-up eats the first byte in flight".
- Inferred for a text host on hjc: `hello\n` sent to a sleeping unit can lose `h` (0x68 alone has 3 rising edges), and the rest becomes `ello` → `BAD COMMAND`. Clean wake: send 0xFF ×3–4 (one rising edge each; any 0xFF that survives is discarded by L127) or a single `\n` (3 rising edges; empty token ignored, and it sets the 30 s stay-awake). Then wait for the 0x85 byte (or about 50 ms) before sending the command. Don't send other bytes >127 (they get echoed and swallow following text for 50 ms).

**JII (`9732b2f`+, all public tags)**, `J src/ambit-1.ino:140-207`:
- Host latch: `HOST_UNKNOWN` (boot default) and `HOST_TEXT` **never sleep**. Only `HOST_BINARY` (latched by a matched 0xAA wake, L219-224) sleeps and sends 0x85 after wake. TEXT releases to UNKNOWN after 120 s idle (L151, L174-178). The 0x85 after setup was removed in `9732b2f` (scripted check). So on JII a text host sees no 0x85, no sleep and no wake loss. A text host must not send 0xAA (that would latch BINARY sleep). 255 is still discarded (L171).
- `d5e9393`..`1be78f4` (pre-`9732b2f`, never tagged) let UNKNOWN sleep (commit subject "keep unknown host discovery awake"): inferred from the commit title only.
- JII `flush_serial` no longer echoes (`J src/data_utils.cpp:38-54`).

## 5. Host-side code in the repos (protocol, timeouts, handshake)

- `H .vscode/examples/Untitled-1.ipynb` (the "notebook protocol"): cell 2 L1-16 `_readline` keeps only bytes 1..127 and returns lines longer than 2 chars (drops 0x85). L18-33 `_wait_for_line(target, input, timeout=1.0)` writes `input+"\n"`. L36-50 `_parse_data_line` needs `l[:2]=="T:"` and `v.isdecimal()` (negatives dropped). L53-57 `Trigger` = write `b"G"`, read **one** line with a 0.5 s timeout. L59-63 actinic = `bytes([65, v])`. Cell 10 L25-32 `hello`→"NEW Name" (result ignored), `ww`→"Start", ""→"Run"; L90 `E`→"Stop"; opened with `serial.Serial(port,115200,rtscts=False)` (L9), no wake bytes, no version check (file lines ~115-121, 577-644). Inferred bug: on hjc 0.0.5+, an `[E] Extra` line makes `Trigger` return `{}` and leaves the T line queued, so every later `Trigger` reads the previous measurement (off by one). On JII the glued `Extra…T:` line is dropped entirely.
- `H par_calibrator.py:4-38` (hjc's own wake handshake): writes `"\r\n"` first (L8), then whenever it receives byte **133** (0x85) it sends `hello\r\n` (L22-28). It probes with `main("hello,", "NEW Name Here", True)` (L104), using a comma as terminator. This is the only in-repo host that waits for 0x85. No in-repo host sends 0xFF (grep of all notebooks and .py: not found).
- `H dual_ambit_v2.ipynb` (file line 173): `ser1.write(("hello"+'\n\r').encode())`. `H .vscode/examples/demo.ipynb:90`: `"hello\n\r"`.
- `J 260605_amBIT_DEMO.ipynb` cell 1: `findDevice` (L2-38) opens the port, `setRTS(False)` "keep the ESP out of bootloader mode", sleeps 0.7 s "let the device finish (re)booting", `reset_input_buffer()` "drop the boot-log", sends `hello\n` and matches `"Ready"`. `send_read_command` (L117-164) sends `hello\n`, waits 0.5 s, then the command, and reads lines until idle.
- `J src/uploader.py:57-75` (hjc-era tool): opens the port and reads 5 s of boot output looking for `invalid header` (blank flash). Uses esptool `--before default_reset` (L81, L93).
- `J tests/openjii_proto_host.cpp:80-144`: asserts INFO gets one bare `status` line without `7A1E3AA1`, and envelopes end with `7A1E3AA1\n`.
- `J README.md:335-353` documents: terminate text lines with `\n`; the openJII app probes `hello\r\n` then `{"command":"INFO"}\n`; a boot banner before the hello reply is expected after DTR/RTS reset; allow the 1 s JSON timeout after a partial JSON request.
- A version handshake that works across versions: hjc has none (not found). JII has `hello` `FW:` and `INFO`.

## Recommended detection sequence (inferred)
1. Open the port, then wait about 0.8 s and drain (a reset banner may arrive; parse `FW: x.y.z` if present).
2. Send `\xff\xff\xff\xff`, wait 50 ms, then `\n`, wait about 250 ms, then drain (strip bytes >127).
3. Send `hello\n` and read lines for 1 s, matching `NEW ` + `Ready`. `FW:` present → JII (version string). Exactly `NEW Name Here Ready` → hjc or Ludo-ambyte. JSON `{"device":"Ambit",…}` → Ludo cloud (no `ww`; unsupported).
4. If it's not JII, optionally send `tttt\n` (136 = hjc, 140 = Ludo) and/or binary `A0 21 02 00×6` in one write right after a text exchange (awake) for Major/Minor/Batch + build date. Or rely on the `[E]` prefix seen in a run.
5. In the run: send `G` bare (no `\n`; newlines count toward the 200 unknown-byte limit). Send `A`+value in one write. Read until a line containing `T:` (search within the line, since JII may glue `Extra…` in front). Treat `[E] `/`Extra`/`NOT ENOUGH` as diagnostics. `NOT ENOUGH` means the run already ended (`Stop` follows). Keep a `G` or `T` at least every 30 s. After `E`, expect `Stop` then `Exit`.
