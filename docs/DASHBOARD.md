# Dashboards

Example cards for the RingConn integration. Replace every `sensor.ringconn_*` entity id with your own (find them under Settings → Devices & services → RingConn → the device → entities). `custom:apexcharts-card` comes from HACS / the Home Assistant Marketplace.

## Sleep hypnogram (stage timeline)

Draws last night's stages as a stepped line. The `data_generator` converts the `stages` attribute of the **last sleep duration** sensor into chart points: deep=1, light=2, REM=3, awake=4, with a closing point at each segment end and a null point where there is a gap between segments.

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Sleep stages (estimate)
graph_span: 24h   # shows last night; narrow to e.g. 12h if you prefer
series:
  - entity: sensor.ringconn_last_sleep_duration   # <-- replace with your entity id
    type: line
    curve: stepline
    data_generator: >
      const levels = { deep: 1, light: 2, rem: 3, awake: 4 };
      const stages = entity.attributes.stages || [];
      const points = [];
      for (let i = 0; i < stages.length; i++) {
        const s = stages[i];
        const level = levels[String(s.stage).toLowerCase()] ?? null;
        points.push([s.start * 1000, level]);
        const next = stages[i + 1];
        if (!next || next.start > s.end) {
          points.push([s.end * 1000, null]);  // gap: break the line
        } else {
          points.push([s.end * 1000, level]); // closing point at segment end
        }
      }
      return points;
apex_config:
  yaxis:
    - min: 0.5
      max: 4.5
      labels:
        formatter: >
          EVAL:function(value) {
            const names = {1: 'Deep', 2: 'Light', 3: 'REM', 4: 'Awake'};
            return names[value] ?? '';
          }
```

## Stage minutes (last night)

```yaml
type: entities
title: Sleep stages (minutes, estimate)
entities:
  - sensor.ringconn_deep_sleep_estimated      # <-- replace entity ids
  - sensor.ringconn_rem_sleep_estimated
  - sensor.ringconn_light_sleep_estimated
  - sensor.ringconn_awake_during_sleep_estimated
  - sensor.ringconn_last_sleep_duration
```

## Nightly totals over time

Use a `statistics-graph` card (needs Home Assistant statistics enabled) or a plain `history-graph` card:

```yaml
type: statistics-graph
title: Sleep minutes per night
entities:
  - sensor.ringconn_deep_sleep_estimated      # <-- replace entity ids
  - sensor.ringconn_rem_sleep_estimated
  - sensor.ringconn_light_sleep_estimated
  - sensor.ringconn_awake_during_sleep_estimated
chart_type: line
period: day
stat_types:
  - max
```

Swap `type: statistics-graph` for `type: history-graph` (and drop `chart_type` / `period` / `stat_types`) if you prefer the built-in raw-history view.
