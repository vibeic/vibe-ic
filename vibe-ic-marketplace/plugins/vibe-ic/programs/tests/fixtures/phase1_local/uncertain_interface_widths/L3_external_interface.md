# L3 — External Interface

## Module 對外端口

| Port group | 寬度 | 方向 | 描述 |
|---|---|---|---|
| `o_gpio` | ≥ 1-bit | output | GPIO 輸出;預設 1 pin,可作為 simple debug bit 或 UART tx |
| (optional) `i_gpio` | optional | input | GPIO 輸入(若 Plugin 採雙向 GPIO) |
