# Sprint 3 Report (November 9, 2026 to December 6, 2026)

## YouTube link of Sprint 3 Video
Sprint 3 demo video is not yet available.

## What's New (User Facing)
- The Spring 2026 versions of Modules 1 and 2 are now part of the repository, with full acquisition folder paths in window titles, persistent chart color and width settings, and safer shutdown while plotting.
- Users can access the Module 1 and 2 user manual online and download Windows executables from tagged releases.
- Ambit protocol definitions and a simulator-backed testing workflow were added as work toward integrating the instrument into Module 2.


## Work Summary (Developer Facing)
Sprint 3 focused on consolidating and improving the lab applications, strengthening project automation, and advancing instrument integration. The Spring 2026 application, supporting data, and documentation were brought into the repository under `apps/legacy/`. The team restored chart-style preferences, displayed full acquisition paths in window titles, fixed crashes when closing the applications during plotting, and corrected misspelled launcher filenames.

The repository gained formatting, linting, and test checks for the legacy application, desktop front end, and Rust workspace, along with release-tag workflows for Windows legacy executables and desktop installers. A Starlight user manual is published through GitHub Pages; the README and brand assets were refreshed, and GitHub task and pull request templates were added. The team also added manual chart-style regression tests, updated measurement protocols, and developed Ambit simulation and protocol tests. Sprint 3 meeting minutes were published, and sections of the testing plan were assigned and completed.

## Unfinished Work
- Ambit integration into Module 2 is still in progress; hardware validation and completion remain open.
- The legacy application still has open data-capture, calibration, and cross-platform autosave issues, and ongoing maintenance remains necessary.
- The Rust + Tauri learning demo is unfinished. Follow-up testing and acceptance planning, including client testing/demo coordination, remain next steps.

## Completed Issues/User Stories
Here are links to the issues that we completed in this sprint:

 [Issue 40](https://github.com/ddelvalfraire/cousins-lab-tools/issues/40)
 [Issue 41](https://github.com/ddelvalfraire/cousins-lab-tools/issues/41)
 [Issue 42](https://github.com/ddelvalfraire/cousins-lab-tools/issues/42)
 [Issue 43](https://github.com/ddelvalfraire/cousins-lab-tools/issues/43)
 [Issue 44](https://github.com/ddelvalfraire/cousins-lab-tools/issues/44)
 [Issue 46](https://github.com/ddelvalfraire/cousins-lab-tools/issues/46)
 [Issue 47](https://github.com/ddelvalfraire/cousins-lab-tools/issues/47)
 [Issue 48](https://github.com/ddelvalfraire/cousins-lab-tools/issues/48)
 [Issue 49](https://github.com/ddelvalfraire/cousins-lab-tools/issues/49)
 [Issue 50](https://github.com/ddelvalfraire/cousins-lab-tools/issues/50)
 [Issue 51](https://github.com/ddelvalfraire/cousins-lab-tools/issues/51)
 [Issue 52](https://github.com/ddelvalfraire/cousins-lab-tools/issues/52)
 [Issue 53](https://github.com/ddelvalfraire/cousins-lab-tools/issues/53)
 [Issue 54](https://github.com/ddelvalfraire/cousins-lab-tools/issues/54)
 [Issue 77](https://github.com/ddelvalfraire/cousins-lab-tools/issues/77)
 [Issue 79](https://github.com/ddelvalfraire/cousins-lab-tools/issues/79)
 [Issue 120](https://github.com/ddelvalfraire/cousins-lab-tools/issues/120)
 [Issue 125](https://github.com/ddelvalfraire/cousins-lab-tools/issues/125)
 [Issue 127](https://github.com/ddelvalfraire/cousins-lab-tools/issues/127)
 [Issue 128](https://github.com/ddelvalfraire/cousins-lab-tools/issues/128)
 [Issue 129](https://github.com/ddelvalfraire/cousins-lab-tools/issues/129)
 [Issue 130](https://github.com/ddelvalfraire/cousins-lab-tools/issues/130)
 [Issue 131](https://github.com/ddelvalfraire/cousins-lab-tools/issues/131)
 [Issue 132](https://github.com/ddelvalfraire/cousins-lab-tools/issues/132)
 [Issue 133](https://github.com/ddelvalfraire/cousins-lab-tools/issues/133)
 [Issue 134](https://github.com/ddelvalfraire/cousins-lab-tools/issues/134)
 [Issue 135](https://github.com/ddelvalfraire/cousins-lab-tools/issues/135)
 [Issue 136](https://github.com/ddelvalfraire/cousins-lab-tools/issues/136)
 [Issue 137](https://github.com/ddelvalfraire/cousins-lab-tools/issues/137)

 
 ## Incomplete Issues/User Stories
- [Issue 27 — Create a Rust + Tauri software learning demo](https://github.com/ddelvalfraire/cousins-lab-tools/issues/27)
- [Issue 72 — Fix calibrations stopping after STOP](https://github.com/ddelvalfraire/cousins-lab-tools/issues/72)
- [Issue 73 — Fix the empty raw-data file saved at STOP in Module 1](https://github.com/ddelvalfraire/cousins-lab-tools/issues/73)
- [Issue 74 — Fix live EZView plotting stopping partway through an acquisition](https://github.com/ddelvalfraire/cousins-lab-tools/issues/74)
- [Issue 75 — Fix cross-platform autosave paths on Linux and macOS](https://github.com/ddelvalfraire/cousins-lab-tools/issues/75)
- [Issue 76 — Maintain the legacy lab application](https://github.com/ddelvalfraire/cousins-lab-tools/issues/76)
- [Issue 138 — Integrate Ambit into Module 2](https://github.com/ddelvalfraire/cousins-lab-tools/issues/138)

## Code Files for Review

 
## Retrospective Summary
Here's what went well:
  * Consolidating the current lab application and supporting materials in one repository
  * Improving automated checks and release workflows across the software projects
  * Adding simulation and regression tests to support instrument and chart-style work
 
Here's what we'd like to improve:
   * Confirm client testing and demo schedules earlier
   * Complete testing and acceptance planning alongside implementation
   * Resolve remaining hardware- and platform-dependent issues
  
Here are changes we plan to implement in the next sprint:
   * Finish Ambit integration and validate it with the instrument
   * Coordinate and run client testing and the planned demo
   * Address open legacy-app issues and continue testing/acceptance planning
