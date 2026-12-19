# Assignment: expected 5 AM run

Worked from `seed.json` with the FR-7.1 and FR-7.3 rules. **Status: computed, not yet hand-checked.** One teammate should redo sections 4 to 7 on paper and sign off below before `expected.json` is trusted as the test oracle (design doc, "The Assignment").

Signed off by: _____  Date: _____

## 1. Distances (straight-line km, warehouse -> shelter)

| | S1 | S2 | S3 | S4 | S5 | S6 |
|---|---|---|---|---|---|---|
| W1 | 3.43 | 7.11 | 10.27 | 14.84 | 7.48 | 26.92 |
| W2 | 6.20 | 6.71 | 2.99 | 11.15 | 12.69 | 24.17 |
| W3 | 12.48 | 17.55 | 8.17 | 2.51 | 22.62 | 13.70 |

## 2. Volunteer supply per pair (count; capacities kg)

| | S1 | S2 | S3 | S4 | S5 | S6 |
|---|---|---|---|---|---|---|
| W1 | 10 | 9 | 8 | 0 | 9 | 0 |
| W2 | 12 | 12 | 12 | 6 | 0 | 0 |
| W3 | 0 | 0 | 6 | 8 | 0 | 0 |
- W1->S1: V01 10, V02 15, V03 8, V04 20, V06 12, V08 18, V10 25, V12 14, V21 10, V22 13 (median 13.5)
- W1->S2: V01 10, V02 15, V04 20, V06 12, V08 18, V10 25, V12 14, V21 10, V22 13 (median 14)
- W1->S3: V02 15, V04 20, V06 12, V08 18, V10 25, V12 14, V21 10, V22 13 (median 14.5)
- W1->S5: V01 10, V02 15, V04 20, V06 12, V08 18, V10 25, V12 14, V21 10, V22 13 (median 14)
- W2->S1: V01 10, V02 15, V04 20, V08 18, V10 25, V11 10, V12 14, V13 8, V14 16, V20 11, V21 10, V22 13 (median 13.5)
- W2->S2: V01 10, V02 15, V04 20, V08 18, V10 25, V11 10, V12 14, V13 8, V14 16, V20 11, V21 10, V22 13 (median 13.5)
- W2->S3: V01 10, V02 15, V04 20, V08 18, V10 25, V11 10, V12 14, V13 8, V14 16, V20 11, V21 10, V22 13 (median 13.5)
- W2->S4: V02 15, V04 20, V08 18, V10 25, V14 16, V22 13 (median 17)
- W3->S3: V10 25, V14 16, V15 12, V16 20, V18 15, V21 10 (median 15.5)
- W3->S4: V10 25, V13 8, V14 16, V15 12, V16 20, V18 15, V21 10, V25 6 (median 13.5)

## 3. Islands

- Island 1: S1, S2, S3, S4, S5, W1, W2, W3
- Left out (no usable pair): S6

## 4. Rank, Pass A (one piece of each shelter's most urgent line; order: top urgency, then days waiting, then id)

- S1 line 1 (sweaters adult_m, u5): 1 from W1
- S5 line 2 (blankets single, u5): 1 from W1
- S2 line 1 (blankets single, u4): 1 from W2
- S4 line 1 (blankets single, u3): 1 from W3
- S3 line 2 (sweaters adult_m, u3): 1 from W2

## 5. Rank, Pass B (priority = 3*urgency + min(days,7) + 2*(1 - fill), recomputed after each piece; ties: days, id, line)

| step | shelter | line | priority | from |
|---|---|---|---|---|
| 1 | S2 | 1 blankets | 18.75 | W2 |
| 2 | S1 | 1 sweaters | 18.71 | W1 |
| 3 | S2 | 1 blankets | 18.50 | W2 |
| 4 | S1 | 1 sweaters | 18.43 | W1 |
| 5 | S2 | 1 blankets | 18.25 | W2 |
| 6 | S1 | 1 sweaters | 18.14 | W1 |
| 7 | S2 | 1 blankets | 18.00 | W1 |
| 8 | S4 | 1 blankets | 17.75 | W3 |
| 9 | S5 | 2 blankets | 17.60 | W1 |
| 10 | S2 | 2 bedsheets | 11.75 | W2 |
| 11 | S4 | 2 shirts | 11.50 | W3 |
| 12 | S2 | 2 bedsheets | 11.50 | W2 |
| 13 | S4 | 2 shirts | 11.25 | W3 |
| 14 | S2 | 2 bedsheets | 11.25 | W2 |
| 15 | S4 | 2 shirts | 11.00 | W3 |
| 16 | S3 | 2 sweaters | 10.83 | W2 |
| 17 | S4 | 2 shirts | 10.75 | W3 |
| 18 | S3 | 1 shirts | 7.67 | W3 |
| 19 | S3 | 1 shirts | 7.50 | W3 |
| 20 | S3 | 1 shirts | 7.33 | W3 |
| 21 | S3 | 1 shirts | 7.17 | W3 |
| 22 | S3 | 1 shirts | 7.00 | W1 |
| 23 | S3 | 1 shirts | 6.83 | W1 |
| 24 | S3 | 1 shirts | 6.67 | W1 |
| 25 | S3 | 1 shirts | 6.50 | W1 |
| 26 | S3 | 1 shirts | 6.33 | W1 |
| 27 | S3 | 1 shirts | 6.17 | W1 |

## 6. Rank result (default warehouse picks)

| shelter | line | warehouse | category/size | qty |
|---|---|---|---|---|
| S1 | R-S1-1#1 | W1 | sweaters adult_m Woollen | 4 |
| S2 | R-S2-1#1 | W1 | blankets single | 1 |
| S2 | R-S2-1#1 | W2 | blankets single | 4 |
| S2 | R-S2-1#2 | W2 | bedsheets double | 3 |
| S3 | R-S3-1#1 | W1 | shirts adult_l T-shirt | 6 |
| S3 | R-S3-1#1 | W3 | shirts adult_l | 4 |
| S3 | R-S3-1#2 | W2 | sweaters adult_m | 2 |
| S4 | R-S4-1#1 | W3 | blankets single | 2 |
| S4 | R-S4-1#2 | W3 | shirts adult_l | 4 |
| S5 | R-S5-1#2 | W1 | blankets single | 2 |

Still open after this run: R-S1-1#2 x3, R-S4-1#1 x2, R-S5-1#1 x3, R-S6-1#1 x3

## 7. Boxes (first-fit-decreasing, box <= pair median capacity; a heavier piece alone up to max; boxes <= volunteers on pair)

- W1->S1 box 1: 2.40 kg (median 13.5, 10 volunteers): 4x sweaters adult_m
- W1->S2 box 1: 1.80 kg (median 14, 9 volunteers): 1x blankets single
- W1->S3 box 1: 1.50 kg (median 14.5, 8 volunteers): 6x shirts adult_l
- W1->S5 box 1: 3.60 kg (median 14, 9 volunteers): 2x blankets single
- W2->S2 box 1: 9.90 kg (median 13.5, 12 volunteers): 4x blankets single, 3x bedsheets double
- W2->S3 box 1: 1.20 kg (median 13.5, 12 volunteers): 2x sweaters adult_m
- W3->S3 box 1: 1.20 kg (median 15.5, 6 volunteers): 4x shirts adult_l
- W3->S4 box 1: 4.80 kg (median 13.5, 8 volunteers): 2x blankets single, 4x shirts adult_l

Pieces left unpacked (stay Open): none
