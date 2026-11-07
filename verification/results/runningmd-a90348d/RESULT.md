# verification/RUNNING.md followed as written (a90348d)

From a clone of a90348d on a Linux host: section 1 (venv with the OpenTelemetry 1.38.0 packages; otelcol-contrib 0.139.0 downloaded and its checksum verified), the harness's own tests, then prepare.sh and the rehearse profile with the documented commands. The rehearse result is in ../soak-clean1/.

## Stages
```
== clone 22:05:04
== clone exit 0
== venv 22:05:05
== venv exit 0
== otelcol 22:05:13
== otelcol exit 0
== harness_tests 22:05:17
== harness_tests exit 0
== prepare 22:05:29
== prepare exit 0
-- ready for the rehearse step (keys on stdin); instance ~/scratch/rteb-runningmd2/rteb/clean1
== done 22:05:29
```
## Harness tests
```
...............................................                          [100%]
47 passed in 4.42s
```
