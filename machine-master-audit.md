# Machine master synchronization audit

Audit date: 2026-10-26

## Result

The simulator catalog loads all **400** records from the canonical `machine-name.json`. The FactoryPulse ZIP's root and public copies are byte-identical, and the main app's `src/data/machinesData.ts` matches the canonical file on all 3,200 compared values across machine ID, code, display name, telemetry key, plant, category, shop floor, and production line.

| Check | Result |
|---|---:|
| Canonical machines | 400 |
| Simulator machines loaded | 400 |
| Matching machine IDs | 400 / 400 |
| Matching machine names | 400 / 400 |
| Duplicate IDs | 0 |
| Duplicate machine codes | 0 |
| Duplicate telemetry keys | 0 |
| Missing canonical machines | 0 |
| Invalid simulator references | 0 |
| Main app parity | Verified against the supplied FactoryPulse ZIP |

Canonical file SHA-256: `5c552a751968164fdc20c417c10b6104adfd1a25167764061a67805c6457b180`

## Counts by plant

| Plant | Machines |
|---|---:|
| Plant A: Precision Machining | 100 |
| Plant B: Powertrain Components | 100 |
| Plant C: Heavy Machining | 100 |
| Plant D: Finishing and Grinding | 100 |

## Counts by machine type

| Machine type | Machines |
|---|---:|
| 5-Axis CNC Machining Center | 65 |
| CNC Vertical Machining Center | 70 |
| CNC Drilling and Tapping Center | 25 |
| CNC Turning Center | 65 |
| CNC Horizontal Machining Center | 75 |
| CNC Mill-Turn Center | 50 |
| CNC Grinding Machine | 50 |

The master also contains 12 shop floors and 89 production lines. The simulator maps `machineId` to its stable telemetry field `machine_id`; UI labels use `displayName`; codes and telemetry keys are retained as separate lookup/display properties. The legacy telemetry field `department` is populated with the canonical `shopFloor`, and `production_line` uses `productionLine`.

Display terminology also maps the simulator graph label `RPM` to FactoryPulse's `Spindle Speed` (master field `spindleRpm`), without changing stored `sensor_name` values. The generic `Vibration` sensor remains unchanged because its `mm/s` reading is not the main app's `Vibration RMS` measure; the other legacy sensor labels have no confident one-to-one match in the main app's labels.

Existing SQLite telemetry, incident/event rows, tables, and API routes were preserved. Startup synchronizes current machine inventory fields with a non-destructive upsert; old records remain untouched. No simulator-only old ID has a canonical match, so no old telemetry or event references were rewritten. New UI selectors and generated telemetry use only canonical IDs.
