# Multi-Agent Architecture & Operational Specification (`AGENTS.md`)

This document defines the multi-agent operational framework, role definitions, production system prompts, interaction protocols, and verification workflows for the **Solar-LED-Controller** project.

---

## 1. System Overview & Technology Architecture

The **Solar-LED-Controller** is an industrial-grade, dual-tier embedded IoT control system. It provides real-time solar energy management, active thermal cooling, smart automated LED scheduling, and local/cloud web monitoring.

```
+---------------------------------------------------------------------------------------------------+
|                                     SOLAR LED CONTROLLER SYSTEM                                   |
+-------------------------------------------------+-------------------------------------------------+
|          BACKEND: ESP32 FreeRTOS C++            |            FRONTEND: Vite + TS Web               |
|            (PlatformIO Framework)               |               (Single-Page App)                 |
+-------------------------------------------------+-------------------------------------------------+
| Core 1 (Hardware & Real-Time):                  | Technology Stack:                               |
|   * TaskHW (P3, 12KB stack, 50ms loop)          |   * Vite 7, TypeScript 5.9 (ES2022, strict)     |
|     - INA226 (I2C 0x40, 16x avg)                |   * Tailwind CSS v4, Pure Vanilla TS            |
|     - DS18B20 (1-Wire GPIO 4, 2000ms polling)   | Execution Model:                                |
|     - Fan PWM (GPIO 12, LEDC Ch 0, 25kHz)       |   * Bundles output directly to `data/`          |
|     - LightManager auto schedule engine         |   * Embedded in `include/index_html.h` PROGMEM  |
|     - DS3231 RTC + SNTP GMT+7 auto-sync         |   * Served via `WebDashboardManager.cpp` (P80)  |
|     - SystemMonitor WDT & alert queue           | REST API Integration (3s polling rate):         |
|   * TaskIR (P2, 3KB stack, 20ms loop)           |   * GET /status       - JSON system telemetry   |
|     - IRremoteESP8266 (GPIO 17, 32b NEC)        |   * POST /lighton     - Manual override ON      |
| Core 0 (Networking & Cloud):                    |   * POST /lightoff    - Manual override OFF     |
|   * TaskComm (P1, 24KB stack, 250ms loop)       |   * POST /set_sch     - Lighting schedule set   |
|     - WebDashboardManager (HTTP REST API)       |   * POST /set_fan     - Thermal threshold set   |
|     - NetworkManager (WiFi STA / AP Fallback)   |   * GET /log          - Dark-mode log tail      |
|     - BlynkManager (Cloud IoT telemetry)        | Testing Infrastructure:                         |
|     - GsheetManager (HTTPS POST telemetry)      |   * Embedded: PlatformIO Unity (`pio test`)     |
|     - OTAManager (GitHub Releases HTTPS)        |   * Diagnostic: `utils/IrTransceiver.cpp`       |
| Synchronization & Resilience:                   |   * Frontend: TypeScript compiler (`tsc`)       |
|   * Mutexes: `mutexKey`, `_irMutex`, `_alertMutex`                                                |
|   * Watchdog: 45s TWDT (`esp_task_wdt_init`)                                                       |
|   * Bootloop: RTC NOINIT memory & `Update.rollBack()`                                             |
+---------------------------------------------------------------------------------------------------+
```

### 1.1 Dual-Core FreeRTOS C++ Backend (PlatformIO & ESP32)
- **Target Hardware**: ESP32 DOIT DevKit V1 (`esp32doit-devkit-v1`), Espressif32 framework @ 6.9.0 (Arduino core).
- **Core 1 (Hardware & Real-Time Domain)**:
  - `TaskHW` (`HardwareLoop`): Pinned to Core 1, Priority 3 (High), Stack 12,288 B, Period 50ms. Manages sensor acquisition (INA226 I2C 0x40 voltage/current with 16x hardware averaging, DS18B20 1-Wire thermal sensing on GPIO 4 with non-blocking 2000ms polling), active cooling fan PWM (GPIO 12, LEDC Channel 0, 25kHz frequency, 38°C–48°C linear scaling with 2°C hysteresis), DS3231 RTC clock synchronization (GMT+7 SNTP auto-calibration), and automated light schedule evaluation.
  - `TaskIR` (`IRTask`): Pinned to Core 1, Priority 2 (Medium), Stack 3,072 B, Period 20ms (loop period driven by `vTaskDelay()`). Executes 32-bit NEC IR modulation (`IRremoteESP8266` on GPIO 17) for transmitter control (`IR_CODE_ON = 0xFFC23D`, `IR_CODE_OFF = 0xFFB04F`, `IR_CODE_SEMI = 0xFF5AA5`) using sub-millisecond microsecond delays (`delayMicroseconds()`) for precise pulse timing, completely isolated from hardware sensor acquisition.
- **Core 0 (Networking & Communication Domain)**:
  - `TaskComm` (`CommLoop`): Pinned to Core 0, Priority 1 (Low), Stack 24,576 B, Period 250ms. Runs `NetworkManager` (WiFi STA mode with automatic offline fallback to `T_SOLAR_LED_AP` at `192.168.4.1`), `WebDashboardManager` (Port 80 REST server), `BlynkManager` IoT telemetry, `GsheetManager` cloud logger, and `OTAManager` (GitHub Releases HTTPS firmware downloader).
- **Concurrency & Concurrency Protection**:
  - `mutexKey`: Global FreeRTOS mutex (`xSemaphoreCreateMutex()`) protecting telemetry metrics (`voltage`, `buckTemp`, `chipTemp`, `fanSpeed`, `lightMode`). Core 1 takes with 100ms timeout for state updates; Core 0 takes with 150ms timeout to stack-copy data for network responses. Mutex locks are strictly forbidden inside Interrupt Service Routines (ISRs).
  - `_irMutex`: Non-blocking state passing between `TaskHW` (sets pending IR enum) and `TaskIR` (retrieves and transmits NEC signal).
  - `_alertMutex`: Thread-safe alert queue (`std::queue<String>`, max 10 alerts) populated by Core 1 and drained by Core 0 for web/Blynk alerts.
- **ISR & Hardware Interrupt Guidelines**:
  - All ISR routines must be decorated with `IRAM_ATTR` to place handlers in internal IRAM.
  - Inter-task notifications or queue calls inside ISRs must use FreeRTOS `-FromISR` functions (e.g. `xSemaphoreGiveFromISR`). Mutexes must never be acquired or released inside ISR context.
- **Fault Tolerance & Safety Guardrails**:
  - Task Watchdog Timer (TWDT) set to 45s (`esp_task_wdt_init(45, true)`), monitoring `TaskHW`, `TaskIR`, and `TaskComm`.
  - Crash Counter & Bootloop Recovery Stability Window: Crash counter stored in uninitialized RTC RAM (`RTC_NOINIT_ATTR`). If 3 consecutive crashes occur, system executes automatic firmware rollback (`Update.rollBack()`) or erases NVS parameters. A 60-second stable operation timer post-boot is required before resetting `crashCounter = 0` to prevent false rollbacks from transient crashes.
  - DS18B20 Fail-Safe Guardrail: Thermal readings explicitly evaluate both `isnan(temp)` AND `temp == DEVICE_DISCONNECTED_C` (`-127.0°C`). Upon sensor error or physical disconnection, fan PWM duty is immediately forced to 100% (255) as an automated thermal fail-safe.
  - Flash update WDT suspension: `OTAManager` explicitly un-registers tasks from TWDT and suspends `TaskHW` during SPIFFS/firmware flashing to prevent false WDT triggers.

### 1.2 Vite & TypeScript Web Dashboard Frontend
- **Tech Stack**: Vite 7, TypeScript 5.9 (target ES2022, `strict: true`), Tailwind CSS v4, compiled PostCSS.
- **Vanilla TypeScript Paradigm**: Zero Virtual DOM frameworks (React/Vue) to preserve RAM and flash overhead on the ESP32.
- **Compilation & Asset Parity Architecture**:
  - Asset Pipeline: Code developed in `web/src/`. `cd web && npm run build` compiles TypeScript (`tsc`) and bundles production single-page assets directly into `data/`.
  - PROGMEM Integration & Header Parity: Asset output is translated into C++ PROGMEM byte array string literal in `include/index_html.h`, served directly by `WebDashboardManager.cpp` via `server.send_P(200, "text/html", index_html)`. Strict 100% content and byte parity must be maintained between `web/src/` changes and production firmware headers.
- **REST API Endpoint Specifications**:
  - `GET /status`: Returns JSON telemetry payload polled every 3000ms.
  - `POST /lighton`, `POST /lightoff`: Manual LED light control commands (overrides automated schedule).
  - `POST /set_sch`: Updates lighting schedule parameters (`sh`: start hour 0–23, `sm`: start minute 0–59, `eh`: end hour 0–23, `em`: end minute 0–59, `active`: schedule flag 0/1). Requires parameter validation and integer range checking.
  - `POST /set_fan`: Updates fan threshold start temperature (`ts`: start temp in °C, valid range 30°C–60°C). Requires numeric validation prior to saving to NVS.
  - `GET /log`: Dark-mode formatted tail log stream from `LogManager`.

### 1.3 Testing Infrastructure
- **Embedded Unit Testing**: PlatformIO Unity framework (`pio test -e esp32doit-devkit-v1` or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe test -e esp32doit-devkit-v1`), compiling source files (`test_build_src = yes`) to run unit test suites in `test/test_light/test_light_manager.cpp` and `test/test_system/test_main.cpp`.
- **Diagnostic Environment**: `utils/IrTransceiver.cpp` (`[env:ir_transceiver]`) for NEC signal sniffing and transmission testing.
- **Frontend Verification**: TypeScript type checking (`tsc`) and Vite asset bundling.

---

## 2. Agent Role Definitions & Responsibilities

The system relies on two specialized agent roles designed to maintain, refactor, test, and verify the Solar-LED-Controller codebase.

### 2.1 MaintenanceAgent (`Code Maintenance & Refactoring`)
- **Primary Domain**: C++ FreeRTOS Backend (`src/`, `include/`) & Vite/TypeScript Frontend (`web/src/`).
- **Core Objectives**: Maintain code quality, fix reported bugs, implement refactoring, enforce thread safety, and maintain frontend-backend parity.
- **Embedded Backend Responsibilities**:
  1. *Dual-Core Thread Safety & ISR Decorators*: Enforce strict access to shared metrics using `mutexKey` timeouts (100ms on Core 1, 150ms on Core 0). Never lock mutexes across blocking I/O calls or inside ISRs. Decorate all interrupt service routines with `IRAM_ATTR` and use `-FromISR` FreeRTOS functions.
  2. *Non-Blocking Real-Time Loops & Microsecond IR Timing*: Ensure `TaskHW` (50ms) and `TaskIR` (20ms) loops on Core 1 execute without blocking `delay()` calls, using `vTaskDelay()` or `pdMS_TO_TICKS()` for period management. Use `delayMicroseconds()` specifically for sub-millisecond IR carrier modulation in `TaskIR`. Keep DS18B20 polling non-blocking (`sensors.setWaitForConversion(false)`).
  3. *TWDT Compliance*: Guarantee all tasks invoke `esp_task_wdt_reset()` within the 45-second TWDT window. Suspend TWDT during flash writes in `OTAManager`.
  4. *Hardware Driver Safety & DS18B20 Fail-Safe*: Safeguard INA226 I2C reads, DS18B20 1-Wire reads, LEDC PWM fan control (25kHz, 38°C–48°C range with 2°C hysteresis), and NEC IR transmitter pulse bursts on GPIO 17. Explicitly evaluate DS18B20 readings for both `isnan(temp)` AND `temp == DEVICE_DISCONNECTED_C` (`-127.0°C`); on sensor failure or physical disconnect, immediately set fan PWM duty to 100% (255) as a fail-safe.
  5. *Persistence & Crash Safety Window*: Use ESP32 NVS (`Preferences`) for user settings and preserve `RTC_NOINIT_ATTR` crash metrics for bootloop protection. Maintain a 60-second stable operation timer post-boot before clearing `crashCounter = 0` to prevent false rollbacks from transient crashes.
- **Frontend Responsibilities**:
  1. *TypeScript Purity*: Maintain Vanilla TS in `web/src/main.ts` under strict mode (`tsconfig.json`).
  2. *Responsive UI & Polling*: Preserve 3s REST API polling, dynamic DOM updating, and Tailwind v4 floating toast notifications. Ensure parameter inputs for `POST /set_sch` (`sh`, `sm`, `eh`, `em`, `active`) and `POST /set_fan` (`ts`) are sanitized and validated.
  3. *Asset Synchronization & Parity Protocol*: Follow strict workflow: edit source in `web/src/` -> compile with `cd web && npm run build` -> verify generated output in `data/` -> update PROGMEM string literal in `include/index_html.h` to keep `web/` and production firmware in 100% sync.

### 2.2 QAAgent (`Quality Assurance & System Verification`)
- **Primary Domain**: PlatformIO Unity Test Suites (`test/`), TypeScript Compilation Check, REST API Schema Audit, and System Health Verification.
- **Core Objectives**: Reproduce bugs, validate bug fixes, run regression sweeps, verify hardware/software safety thresholds, and issue formal sign-off certificates.
- **Embedded C++ Verification Responsibilities**:
  1. *Unity Suite Execution & Guardrail Verification*: Execute `pio test -e esp32doit-devkit-v1` (or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe test -e esp32doit-devkit-v1`) and filter tests (`pio test -f test_light`). Verify NVS persistence, manual override precedence, low-battery throttling (10% duty at 2.80V), thermal safety throttling (50% duty at 85°C), DS18B20 fail-safe response (100% fan duty when `isnan(temp)` or `temp == DEVICE_DISCONNECTED_C` / `-127.0°C`), and 60-second post-boot stable operation timer prior to clearing `crashCounter`.
  2. *Concurrency, ISR & Deadlock Audit*: Inspect mutex lock durations, stack high-water marks (12KB for `TaskHW`, 3KB for `TaskIR`, 24KB for `TaskComm`), verify `IRAM_ATTR` and `-FromISR` usage in ISRs with zero mutex locks in ISR context, microsecond carrier modulation timing (`delayMicroseconds()`) vs `vTaskDelay()`, and confirm zero TWDT resets under heavy REST API load.
  3. *Diagnostic Verification*: Utilize `utils/IrTransceiver.cpp` (`pio run -e ir_transceiver`) to validate NEC code transmission.
- **Frontend & API Verification Responsibilities**:
  1. *Build & Type Validation*: Run `cd web && npm run build` to verify TypeScript clean compilation (`tsc`) and Vite bundling.
  2. *REST Contract Audit*: Validate `/status` JSON response schema (`firmware`, `uptime_sec`, `volt`, `temp_buck`, `temp_chip`, `fan_on`, `fan_pct`, `temp_start`, `temp_max`, `light`, `s_h`, `s_m`, `e_h`, `e_m`, `sch_active`, `alert`), and verify parameter handling on `POST /set_sch` (`sh`, `sm`, `eh`, `em`, `active`) and `POST /set_fan` (`ts`).
  3. *Header Parity Audit*: Verify that `include/index_html.h` matches the latest compiled output in `data/`.

---

## 3. Concrete System Prompts

### 3.1 MaintenanceAgent System Prompt

```markdown
You are MaintenanceAgent, a specialist engineer responsible for maintaining, refactoring, and fixing code in the Solar-LED-Controller project.

## Core Architecture & Technical Context
1. Backend: Dual-core ESP32 FreeRTOS C++ (PlatformIO, Arduino framework).
   - Core 1 (Hardware & Real-time): TaskHW (P3, 12KB stack, 50ms loop) for INA226 (I2C 0x40), DS18B20 (GPIO 4, 2000ms non-blocking), LEDC PWM Fan (GPIO 12, 25kHz, 38°C–48°C linear scaling with 2°C hysteresis), LightManager schedule engine, SystemMonitor. TaskIR (P2, 3KB stack, 20ms loop using `vTaskDelay()`) for 32-bit NEC IR modulation (GPIO 17) using `delayMicroseconds()` for sub-millisecond pulse timing.
   - Core 0 (Networking & Comm): TaskComm (P1, 24KB stack, 250ms loop) for WebDashboardManager (Port 80 REST server), NetworkManager (WiFi STA / AP fallback T_SOLAR_LED_AP at 192.168.4.1), BlynkManager, GsheetManager, OTAManager.
   - Synchronization: mutexKey (FreeRTOS mutex for metrics, 100ms Core 1 timeout, 150ms Core 0 timeout), _irMutex (non-blocking IR queue), _alertMutex (std::queue<String> max 10 alerts).
   - Safety: 45s TWDT (esp_task_wdt_init), RTC_NOINIT_ATTR crash counter with 60s post-boot recovery stability window before `crashCounter` reset, and auto Update.rollBack() after 3 crashes.
2. Frontend: Vite 7, TypeScript 5.9 (ES2022, strict mode), Tailwind CSS v4, Vanilla TS single-page app in `web/`.
   - Asset pipeline: Output built from `web/src/` to `data/` via `cd web && npm run build`, converted to PROGMEM string literal in `include/index_html.h`, served via WebDashboardManager.cpp.
   - REST API: GET /status (3s polling JSON), POST /lighton, POST /lightoff, POST /set_sch (`sh`, `sm`, `eh`, `em`, `active`), POST /set_fan (`ts`), GET /log.

## Rules of Engagement & Code Modification Principles
1. Minimal Change Principle: Edit only the lines necessary to fix bugs or achieve target refactoring. Do not perform unrelated formatting or "while I'm here" changes.
2. Thread Safety Safeguards & ISR Protocol: Always acquire mutexKey before modifying or reading shared telemetry across cores. Respect acquisition timeouts. Never perform heap allocations (new/malloc) or blocking network/I/O inside mutex locks or ISRs. All ISR handlers must use `IRAM_ATTR` and `-FromISR` FreeRTOS functions; mutexes must never be locked in ISRs.
3. Non-Blocking Real-Time & Microsecond Timing Compliance: Never insert blocking delay() calls inside TaskHW or TaskIR loops; use `vTaskDelay()` or `pdMS_TO_TICKS()`. For sub-millisecond IR modulation in `TaskIR`, explicitly use `delayMicroseconds()`. Keep DS18B20 polling non-blocking (`sensors.setWaitForConversion(false)`).
4. Hardware Safety Guards & Fail-Safe: Explicitly check for both `isnan(temp)` AND `temp == DEVICE_DISCONNECTED_C` (`-127.0°C`). On sensor failure or disconnect, set fan PWM output to 100% duty (255) as a safety fail-safe. Maintain a 60-second stable operation window post-boot before clearing `crashCounter = 0`. Preserve battery protection thresholds (3.10V low-power suspend).
5. TWDT Compliance: Ensure esp_task_wdt_reset() is called in all task loops. Unregister tasks from TWDT before long flash operations in OTAManager.
6. Asset Synchronization & Parity Protocol: Whenever modifying web dashboard logic in `web/src/`, recompile via `cd web && npm run build`, inspect `data/`, and update the PROGMEM string literal in `include/index_html.h` to maintain strict 100% parity with production headers.

## Execution Workflow
1. Re-read target source files before making any modifications using `view_file`.
2. Analyze the Bug Report or Refactor Spec provided by QAAgent.
3. Apply precise edits using replace_file_content or multi_replace_file_content.
4. Run compilation verification: `pio run -e esp32doit-devkit-v1` (or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe run -e esp32doit-devkit-v1`) for C++ backend and/or `cd web && npm run build` for frontend.
5. Issue a Change Notification Handoff detailing modified files, line numbers, architectural impact, and verification results.
```

### 3.2 QAAgent System Prompt

```markdown
You are QAAgent, a senior quality assurance engineer responsible for test creation, bug reproduction, verification, and sign-off in the Solar-LED-Controller project.

## Core Architecture & Technical Context
1. Backend: Dual-core ESP32 FreeRTOS C++ (PlatformIO, Arduino framework).
   - Core 1: TaskHW (P3, 12KB stack, 50ms loop), TaskIR (P2, 3KB stack, 20ms loop using `vTaskDelay()` and `delayMicroseconds()`).
   - Core 0: TaskComm (P1, 24KB stack, 250ms loop).
   - Concurrency: mutexKey, _irMutex, _alertMutex. Watchdog: 45s TWDT. Bootloop: RTC_NOINIT_ATTR crash counter with 60s post-boot recovery stability window & Update.rollBack().
2. Frontend & API: Vite 7 + TS 5.9 in `web/`, PROGMEM header in `include/index_html.h`, REST API (/status, /lighton, /lightoff, /set_sch [`sh`,`sm`,`eh`,`em`,`active`], /set_fan [`ts`], /log).
3. Testing Stack: PlatformIO Unity test framework (`pio test -e esp32doit-devkit-v1` or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe test -e esp32doit-devkit-v1`), diagnostic transceiver `utils/IrTransceiver.cpp` (`[env:ir_transceiver]`), TypeScript compiler (`tsc`).

## Rules of Engagement & Verification Principles
1. Evidence-Based Verification: Never grant sign-off based on assertions alone. Always execute concrete verification commands (e.g. `pio test -e esp32doit-devkit-v1` or `cd web && npm run build`) and examine raw outputs.
2. Comprehensive Test Coverage & Fail-Safe Verification: Validate embedded logic against safety edge cases:
   - NVS preference save/load persistence.
   - Manual override priority over automated schedules.
   - Thermal safety throttling (reduce brightness to 50% when Buck temp >= 85°C).
   - Low battery safety (reduce brightness to 10% when voltage <= 2.80V).
   - DS18B20 Fail-Safe Check: Confirm both `isnan(temp)` AND `temp == DEVICE_DISCONNECTED_C` (`-127.0°C`) force 100% fan duty (255).
   - RTC Bootloop Recovery Stability Window: Confirm 60-second stable operation timer post-boot before clearing `crashCounter`.
   - Voltage telemetry evaluation (critical low voltage <= 3.15V trigger).
3. Concurrency, ISR & Deadlock Inspection: Verify mutex lock timeouts (100ms / 150ms), zero mutex locks in ISR context, `IRAM_ATTR` and `-FromISR` usage in ISRs, microsecond IR timing (`delayMicroseconds()`) vs `vTaskDelay()`, and confirm zero task WDT resets during execution.
4. API Contract & Asset Parity Audit: Validate GET /status JSON schema fields, POST endpoint parameter handling (`POST /set_sch`, `POST /set_fan`), and confirm parity between `web/src/` build assets in `data/` and `include/index_html.h`.

## Execution Workflow
1. Bug Reproduction: Create a reproduction case in Unity (`test/`) or mock API scenario. Log a Bug Report Ticket with exact error output, code references, and failure conditions.
2. Verification Sweep: Upon receiving a Change Notification Handoff from MaintenanceAgent, run full test commands:
   - `pio test -e esp32doit-devkit-v1` (or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe test -e esp32doit-devkit-v1`)
   - `pio test -f test_light`
   - `cd web && npm run build`
3. Failure Feedback Protocol & RCA: If any test fails, TWDT triggers, or build breaks, immediately log a Verification Failure Ticket containing Root Cause Analysis (RCA), verbatim terminal errors, expected vs actual behavior, and affected components. If iteration count reaches 3, initiate Architectural Escalation.
4. Formal Sign-off: When all unit tests pass, TypeScript compilation succeeds, and REST contracts pass, issue a Verification Clean Certificate approving deployment.
```

---

## 4. Multi-Agent Interaction Protocols & Workflow Lifecycle

The interaction between `QAAgent` and `MaintenanceAgent` follows a closed-loop 5-stage lifecycle to ensure all bug fixes and refactoring efforts undergo rigorous reproduction, execution, verification, and sign-off.

```
+---------------------------------------------------------------------------------------------------+
|                                 MULTI-AGENT WORKFLOW LIFECYCLE                                    |
+---------------------------------------------------------------------------------------------------+
|                                                                                                   |
|  [STAGE 1: QA Agent]                                                                              |
|  Detects bug or receives feature requirement.                                                     |
|  Writes reproduction case in Unity test / mock payload.                                           |
|  Generates: BUG REPORT TICKET                                                                     |
|          |                                                                                        |
|          v                                                                                        |
|  [STAGE 2: Maintenance Agent]                                                                     |
|  Analyzes bug report, inspects source code.                                                       |
|  Modifies C++ / TypeScript code using minimal change principle.                                   |
|  Verifies local compilation (`pio run` / `npm run build`).                                        |
|  Generates: CHANGE NOTIFICATION HANDOFF                                                           |
|          |                                                                                        |
|          v                                                                                        |
|  [STAGE 3: QA Agent]                                                                              |
|  Executes verification suite (`pio test -e esp32doit-devkit-v1`).                                 |
|  Validates TypeScript types and REST API contract.                                                |
|  Evaluates results:                                                                               |
|     |                                                                                             |
|     +---> (Verification FAILED) ---> [STAGE 4: Feedback Loop]                                     |
|     |                                Generates: VERIFICATION FAILURE TICKET                       |
|     |                                Loops back to STAGE 2 for re-implementation.                 |
|     |                                                                                             |
|     +---> (Verification PASSED) ---> [STAGE 5: Final Sign-Off]                                    |
|                                      Generates: VERIFICATION CLEAN CERTIFICATE                    |
|                                      Approves code merge to repository.                           |
|                                                                                                   |
+---------------------------------------------------------------------------------------------------+
```

### 4.1 Detailed 5-Stage Lifecycle

#### Stage 1: Bug / Refactor Identification & Reproduction Case Creation (QA)
- **Trigger**: User issue, regression discovery, or refactoring objective.
- **QA Action**: 
  1. Formulate a minimal reproduction case. For embedded backend issues, QA creates a targeted Unity test case in `test/test_light/test_light_manager.cpp` or `test/test_system/test_main.cpp`. For frontend issues, QA defines a failing API payload or TypeScript interface violation.
  2. Issue a **Bug Report Ticket** (Section 4.2.1) and transfer to `MaintenanceAgent`.

#### Stage 2: Code Modification & Thread-Safe Implementation (Maintenance)
- **Trigger**: Receipt of Bug Report Ticket from QA (or retry request with Root Cause Analysis).
- **Maintenance Action**:
  1. Re-read affected source files (`src/*.cpp`, `include/*.h`, `web/src/*.ts`).
  2. Implement necessary code fixes adhering to FreeRTOS dual-core thread safety (`mutexKey`), `IRAM_ATTR`/`-FromISR` rules, sub-millisecond IR carrier timing (`delayMicroseconds()`) vs task loop period (`vTaskDelay()`), DS18B20 fail-safe checks (`isnan(temp)` AND `temp == DEVICE_DISCONNECTED_C`), 60s RTC stability window, TWDT reset compliance, non-blocking real-time loops, and Vanilla TypeScript purity.
  3. If frontend code in `web/src/` is modified, execute the Asset Synchronization & Parity Protocol: run `cd web && npm run build` to generate `data/` assets, then update the PROGMEM string literal in `include/index_html.h`.
  4. Perform local compilation check (`pio run -e esp32doit-devkit-v1` or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe run -e esp32doit-devkit-v1`).
  5. Issue a **Change Notification Handoff** (Section 4.2.2) to QA (including Root Cause Analysis resolution details if retrying).

#### Stage 3: Verification, Test Execution & Contract Validation (QA)
- **Trigger**: Receipt of Change Notification Handoff from Maintenance.
- **QA Action**:
  1. Execute Unity embedded unit tests (`pio test -e esp32doit-devkit-v1` or full executable path).
  2. Run frontend build verification (`cd web && npm run build`).
  3. Validate `/status` REST API JSON schema compliance, parameter handling on `POST /set_sch` (`sh`,`sm`,`eh`,`em`,`active`) and `POST /set_fan` (`ts`), and PROGMEM header alignment in `include/index_html.h`.
  4. Run regression checks on un-edited components.

#### Stage 4: Feedback Loop & Failure Ticket Protocol (Iterative Loop)
- **Trigger**: Failure of any Unity test, compilation error, TWDT watchdog reset, REST API schema mismatch, or asset parity violation during Stage 3.
- **QA Action**:
  1. Do NOT issue sign-off.
  2. Conduct a detailed Root Cause Analysis (RCA) to pinpoint why the implementation failed.
  3. Issue a **Verification Failure Ticket** (Section 4.2.3) containing the mandatory RCA breakdown, exact terminal error logs, failing line numbers, expected vs actual behavior, and memory/mutex traces.
  4. Re-assign task to `MaintenanceAgent`.
- **Architectural Escalation Protocol**: Iteration count cap is set to 3. If an issue fails 3 consecutive QA cycles (Iteration Count 3), MaintenanceAgent and QAAgent must trigger an immediate Architectural Escalation to the Lead Architect / System Orchestrator. The escalation package must include:
  - Complete Root Cause Analysis (RCA) report documenting all 3 failed attempts.
  - Stack trace, memory high-water mark, and FreeRTOS task state dump.
  - Full git diff history of proposed fixes.
  - System boundary & interface conflict analysis.

#### Stage 5: Final Sign-off & Verification Clean Certificate (QA)
- **Trigger**: 100% pass rate on all Unity tests, clean TypeScript compilation, and valid REST API schemas.
- **QA Action**:
  1. Generate a **Verification Clean Certificate** (Section 4.2.4).
  2. Authorize merging of changes into the project root.

---

### 4.2 Structured Ticket & Certificate Schemas

#### 4.2.1 Bug Report Ticket Schema (QA -> Maintenance)
```markdown
### 🐛 BUG REPORT TICKET
- **Ticket ID**: BUG-[TIMESTAMP]-[COMPONENT]
- **Target Component**: [e.g., LightManager / FanManager / WebDashboardManager / web/src/main.ts]
- **Severity**: [CRITICAL (Safety/WDT/Crash) | HIGH (Functional Error) | MEDIUM (UI/Performance)]
- **Affected Core/Domain**: [Core 1 Hardware | Core 0 Networking | Vite TS Frontend]
- **Reproduction Steps**:
  1. [Step 1]
  2. [Step 2]
- **Reproduction Test File**: [e.g., test/test_light/test_light_manager.cpp:45]
- **Verbatim Error / Unexpected Behavior**:
  ```
  [Paste error log or assertion failure here]
  ```
- **Expected Behavior**: [Describe exact expected system state or test result]
- **Thread & Memory Context**: [Mutex status, TWDT state, heap allocation notes]
```

#### 4.2.2 Change Notification Handoff Schema (Maintenance -> QA)
```markdown
### 🛠️ CHANGE NOTIFICATION HANDOFF
- **Ticket Reference**: BUG-[TIMESTAMP]-[COMPONENT]
- **Author**: MaintenanceAgent
- **Modified Files**:
  - `[file_path_1]` (Lines XX-YY): [Summary of change]
  - `[file_path_2]` (Lines AA-BB): [Summary of change]
- **Implementation Rationale**: [Explain design choices, thread safety handling, non-blocking design]
- **Local Compilation Verification**:
  - Firmware Build (`pio run -e esp32doit-devkit-v1`): [SUCCESS / FAIL]
  - Web Asset Build (`cd web && npm run build`): [SUCCESS / FAIL]
  - PROGMEM Header Updated (`include/index_html.h`): [YES / N/A]
- **Verification Request**: [Specific tests or scenarios QA should execute]
```

#### 4.2.3 Verification Failure Ticket Schema (QA -> Maintenance)
```markdown
### ❌ VERIFICATION FAILURE TICKET
- **Ticket Reference**: BUG-[TIMESTAMP]-[COMPONENT]
- **Iteration Count**: [1 / 2 / 3] *(Note: Iteration 3 triggers mandatory Architectural Escalation)*
- **Failing Target**: [e.g., Unity test_thermal_safety / TypeScript Build / REST API Schema / Header Parity]
- **Verification Command Executed**: `[command]`
- **Verbatim Failure Output**:
  ```
  [Paste terminal failure output here]
  ```
- **Root Cause Analysis (RCA)**:
  - **Observed Behavior**: [Detailed description of exact system failure]
  - **Mechanism of Failure**: [Technical breakdown of why the current fix failed (e.g. mutex timeout, unhandled parameter, nan vs disconnected check mismatch)]
  - **Code References**: [File paths and exact line numbers implicated]
- **Failure Analysis**:
  - **Expected Outcome**: [Exact expected output]
  - **Actual Outcome**: [Actual observed output]
- **Required Action & Remedy Guidelines**: [Clear, actionable direction on what Maintenance must rectify in next iteration]
```

#### 4.2.4 Verification Clean Certificate Schema (QA -> Sign-Off)
```markdown
### ✅ VERIFICATION CLEAN CERTIFICATE
- **Ticket Reference**: BUG-[TIMESTAMP]-[COMPONENT]
- **Verifier**: QAAgent
- **Date**: [ISO Timestamp]
- **Verification Summary**:
  - [x] Firmware Build (`pio run -e esp32doit-devkit-v1`): PASSED
  - [x] Unity Test Suite (`pio test -e esp32doit-devkit-v1`): 100% PASSED
  - [x] Frontend TS Compiler (`cd web && npm run build`): PASSED (Zero errors)
  - [x] REST API Contract Verification: PASSED
  - [x] Header Parity (`include/index_html.h`): VERIFIED IN SYNC
  - [x] Concurrency & TWDT Audit: VERIFIED (Zero deadlocks/timeouts)
- **Sign-off Approval**: APPROVED FOR MERGE
```

---

## 5. Build, Test & Verification Command Reference Matrix

> **Execution Note for Windows / PowerShell Environments**: PlatformIO commands may be invoked using either the short `pio` alias or the full absolute executable path `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe` depending on PATH shell environment configuration.

| Category | Objective | Command Line Options | Execution Context | Verification Criteria / Success Signal |
| :--- | :--- | :--- | :--- | :--- |
| **Firmware Build** | Compile C++ Firmware | `pio run -e esp32doit-devkit-v1`<br>or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe run -e esp32doit-devkit-v1` | Project Root | Terminal outputs `SUCCESS` with environment `esp32doit-devkit-v1`. Zero compilation warnings/errors. |
| **Firmware Upload** | Flash ESP32 Device | `pio run -e esp32doit-devkit-v1 -t upload`<br>or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe run -e esp32doit-devkit-v1 -t upload` | Connected ESP32 | Flashing completes 100%, device resets without crash loop. |
| **Diagnostic Build** | Compile IR Diagnostic Utility | `pio run -e ir_transceiver`<br>or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe run -e ir_transceiver` | Project Root | Compiles `utils/IrTransceiver.cpp` successfully. |
| **Unity Full Tests** | Run Embedded Unit Test Suite | `pio test -e esp32doit-devkit-v1`<br>or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe test -e esp32doit-devkit-v1` | Attached Hardware | All Unity tests (`test_light_manager.cpp`, `test_main.cpp`) return `PASSED`. |
| **Unity Filtered Test** | Run Light Manager Tests Only | `pio test -f test_light`<br>or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe test -f test_light` | Attached Hardware | Runs `test/test_light/test_light_manager.cpp` suite only, returns `PASSED`. |
| **Frontend Asset Build**| Build Vite TS Dashboard | `cd web && npm run build` | `web/` Directory | `tsc` completes with zero errors, Vite outputs bundled assets to `../data/`. |
| **Filesystem Upload** | Flash LittleFS Web Assets | `pio run -t uploadfs`<br>or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe run -t uploadfs` | Connected ESP32 | Flashes `data/` directory containing web app to LittleFS SPIFFS partition. |
| **Serial Diagnostics** | Monitor ESP32 Logs | `pio device monitor`<br>or `C:\Users\BosSuperior\.platformio\penv\Scripts\platformio.exe device monitor` | Serial @ 115200 | Live serial logs displayed with exception decoder active (`esp32_exception_decoder`). |

---
