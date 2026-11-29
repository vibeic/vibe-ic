# Irrigation valve monitor

```json
{
  "analog_blocks": [
    {
      "name": "water_monitor",
      "type": "comparator",
      "count": 1,
      "instances": [
        {
          "name": "monitor_core"
        }
      ],
      "spec": {
        "specs": [
          {
            "name": "Comparator threshold at tank_sense",
            "target": 1.25,
            "unit": "V"
          },
          {
            "name": "Comparator threshold at pressure_sense",
            "target": 0.85,
            "unit": "V"
          },
          {
            "name": "Comparator trip time at tank_sense",
            "max": 12,
            "unit": "ns"
          },
          {
            "name": "Vout",
            "target": 1.8,
            "unit": "V"
          }
        ]
      }
    }
  ]
}
```
