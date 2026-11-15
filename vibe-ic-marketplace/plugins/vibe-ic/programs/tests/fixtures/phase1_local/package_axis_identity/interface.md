# External interface

## Design Parameters

| Parameter | Default | Description |
|---|---|---|
| MODE | 0 | First independent mode selection |
| mode | 1 | Second independent mode selection |

## Package binding

| Signal | Direction | Package pin at `MODE = 0` | Package pin at `mode = 1` | Package pin for other modes | Description |
|---|---|---|---|---|---|
| data_in | input | 40 | 41 | MODE + 7 | The two mode selections are independent. |
