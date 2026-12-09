# Legacy instrument tools

Python applications for mass spectrometers and plant respiration research in the WSU Cousins Plant Biology Lab.

## Modules

- **Modules 1 and 2:** mass-spectrometer applications with acquisition-folder and EZView input, plots, mean bars, calibration, sample results, and exports. Module 1 also includes a calculations view and all-data session save/load.
- **Module 3:** visualizes mass-spectrometer data.
- **Module 4:** reformats data from a secondary mass spectrometer and creates a folder of output files when run.

## Start with the researcher workflow

Read the [user manual](https://ddelvalfraire.github.io/cousins-lab-tools/) for importing data, plotting, mean bars, calibration, results, and export. Each manual page identifies the application versions it covers.

The [Windows Module 1 and 2 release candidate](https://github.com/ddelvalfraire/cousins-lab-tools/releases/tag/legacy-v0.2.0-rc.2) contains `LabView_module_1.exe` and `LabView_module_2.exe`. The applications use Windows document-folder conventions.

## Setup and launch from source

Install the dependencies for the module you want to run.

### Modules 1 and 2

From the repository root:

```sh
cd apps/legacy
python -m pip install -r Code/Module_Main_1_3/Application/requirements.txt
python -m Code.Module_Main_1_3.Application.MainAndBuildFiles.mainModule1
```

For Module 2, replace `mainModule1` with `mainModule2`.

Run from `apps/legacy` so the `Code` package resolves. To build Windows executables, install `requirements-build.txt`, then run `build.bat` from that directory. The executables are written to `apps/legacy/dist`. Module 2 bundles the Ambit protocols from `Code/Module_Main_1_3/Application/protocols`, so the Ambit dialog lists them under **Built-in protocol**; **Load protocol** still opens any other protocol file.

### Try the Ambit UI without hardware

From `apps/legacy`, run:

```sh
python -m tools.ambit_sim.demo              # use the window yourself
python -m tools.ambit_sim.demo --scripted   # guided walkthrough
```

The demo opens the real Ambit dialog on a simulated Ambit (COM4, hjc
firmware 0.0.5, starting asleep) and a simulated LED pulser (COM3, blank-line
framing, ignores input for 1.5 s after opening). A bench panel beside the
dialog shows the Ambit's state, which LEDs are lit and which sample is in
front of the Ambit: a leaf, or a blank (no chlorophyll) for measuring the
offset. The simulated Ambit injects a few faults seen in the lab, counted from
power-on: an `[E] Extra 4 byte in FIFO` warning before reading 9, a lost
trigger at trigger 60 and a 700 ms late reply at reading 120. Choose a protocol
under **Built-in protocol** (the files in
`Code/Module_Main_1_3/Application/protocols`), choose the blank and click
**Measure offset**, then choose the leaf and click **Connect and start**.
`--scripted` runs the lights test, the offset measurement, `protocol_5.json`
with the measured offset, and a window close during a run, and saves the files
to a temporary folder or `--folder PATH`. Only the simulated ports can be
opened in this process; the normal Module 2 launcher still uses real hardware.
Simulated values are not scientific data.

The protocol and fault tests run without a display:

```sh
python -m pytest tests -k ambit
```

### Modules 3 and 4

For Module 3, start from the repository root:

```sh
python -m pip install -r apps/legacy/module3/application/requirements.txt
cd apps/legacy/module3/application/mainUI
python main.py
```

For Module 4, start from the repository root:

```sh
cd apps/legacy/module4/application
python -m pip install -r requirements.txt
python main.py
```

For Modules 3 and 4, run PyInstaller from the relevant `application` directory using its `main.spec` file.

## Regression check

From the repository root, with the legacy dependencies installed in `.venv`:

```sh
.venv/bin/python apps/legacy/tests/check_capture_titles.py
```

Manual test cases for Modules 1 and 2 are in [documentation/testing](../../documentation/testing/).

## Historical paths

Older documentation may refer to standalone `module1/application/` and `module2/application/` folders. Modules 1 and 2 now share the code under `apps/legacy/Code/Module_Main_1_3/`. Project reports and history remain in [documentation](../../documentation/).
