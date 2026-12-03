# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      173 |       53 |     69% |56-59, 122-123, 129-167, 189-212, 243, 247-251, 262-263, 281-282 |
| custom\_components/roommind/binary\_sensor.py                      |      129 |        1 |     99% |        92 |
| custom\_components/roommind/climate.py                             |      634 |       82 |     87% |189, 259, 369, 382, 388-392, 418, 420, 457, 464, 475, 497-499, 501-503, 513-515, 529-544, 557, 561, 565, 569, 573, 580, 597, 604, 607, 609, 615, 617, 662-663, 667, 672, 674, 743, 745, 799-800, 802, 832-843, 851, 854, 861, 874, 897, 902, 912-920, 923-928, 931, 937, 940-941, 984, 988-990, 997 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      197 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/adaptive\_fan.py               |       61 |        4 |     93% |67, 71, 89-90 |
| custom\_components/roommind/control/analytics\_simulator.py        |      208 |        2 |     99% |    53, 85 |
| custom\_components/roommind/control/direct\_valve.py               |      130 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1166 |       55 |     95% |218-219, 225-226, 238-248, 564-566, 584-585, 620-623, 634-641, 654-655, 960, 1110-1112, 1118-1119, 1151, 1457-1458, 1504, 1629, 1713, 1726-1740, 1906-1907, 1913, 2403, 2405, 2420, 2425, 2430 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      326 |        0 |    100% |           |
| custom\_components/roommind/control/residual\_heat.py              |       41 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       81 |        1 |     99% |        72 |
| custom\_components/roommind/control/thermal\_model.py              |      494 |       14 |     97% |942-957, 1201-1205 |
| custom\_components/roommind/coordinator.py                         |     2957 |      183 |     94% |215-216, 400, 702-703, 716-717, 745-746, 1018-1019, 1076-1077, 1102-1103, 1443, 1477, 1488, 1517, 1519, 1522-1532, 1583, 1642, 1665-1666, 1679-1680, 1909, 1930-1931, 2095, 2100, 2162, 2370-2371, 2446-2449, 2545, 2561-2562, 3060-3062, 3102, 3202, 3225, 3240, 3264, 3272, 3291, 3310, 3316, 3326, 3332-3333, 3346, 3363, 3552, 3910-3911, 3919-3921, 3923, 3925, 3927-3928, 3930, 4003-4005, 4012-4022, 4024, 4063, 4080, 4082, 4096-4097, 4167, 4370, 4418, 4436, 4484, 4590-4591, 4624-4625, 4699, 4747, 5038, 5052-5053, 5079, 5096-5097, 5106, 5238, 5240, 5484, 5491-5494, 5497-5505, 5511-5518, 5524-5527, 5535-5538, 5556-5559, 5563-5566, 5622, 5625-5631, 5635-5638, 5790, 5798, 5800, 5802, 5834, 5843, 5897, 5902, 5904, 5907, 5910, 5955, 5969, 6004, 6006, 6009, 6012, 6027, 6030-6031, 6048, 6158, 6207-6208, 6223-6228, 6245-6246 |
| custom\_components/roommind/device\_hold\_services.py              |       38 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      235 |        3 |     99% |105, 108, 120 |
| custom\_components/roommind/fan.py                                 |       82 |       13 |     84% |77-78, 92, 109-113, 116-117, 121-122, 125 |
| custom\_components/roommind/heat\_source\_services.py              |       18 |        5 |     72% |     33-37 |
| custom\_components/roommind/humidifier.py                          |       66 |        6 |     91% |74, 79-80, 100, 103-104 |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      128 |        0 |    100% |           |
| custom\_components/roommind/managers/boiler\_manager.py            |      426 |       15 |     96% |325, 351, 353, 363-364, 369, 405, 431-432, 451-453, 466-467, 635 |
| custom\_components/roommind/managers/cold\_room\_manager.py        |       46 |        0 |    100% |           |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      358 |        8 |     98% |121, 182, 207, 266-267, 331, 339, 449 |
| custom\_components/roommind/managers/cover\_manager.py             |      197 |        0 |    100% |           |
| custom\_components/roommind/managers/cover\_orchestrator.py        |      165 |        1 |     99% |       176 |
| custom\_components/roommind/managers/dehumidifier\_manager.py      |      515 |        8 |     98% |179, 335-336, 459-460, 562, 579-580 |
| custom\_components/roommind/managers/device\_hold\_manager.py      |      125 |        0 |    100% |           |
| custom\_components/roommind/managers/ekf\_training\_manager.py     |       63 |        0 |    100% |           |
| custom\_components/roommind/managers/energy\_manager.py            |      377 |        5 |     99% |73, 222, 285, 336, 343 |
| custom\_components/roommind/managers/head\_offset\_tracker.py      |      202 |        1 |     99% |       328 |
| custom\_components/roommind/managers/heat\_source\_orchestrator.py |      171 |        7 |     96% |95, 99, 102, 106, 121, 133, 306 |
| custom\_components/roommind/managers/heating\_stats.py             |      165 |        0 |    100% |           |
| custom\_components/roommind/managers/model\_inputs.py              |       42 |        0 |    100% |           |
| custom\_components/roommind/managers/mold\_manager.py              |      188 |        2 |     99% |     82-83 |
| custom\_components/roommind/managers/pending\_shutdowns.py         |       64 |        1 |     98% |        56 |
| custom\_components/roommind/managers/power\_budget\_manager.py     |      354 |        4 |     99% |345, 392-393, 456 |
| custom\_components/roommind/managers/recent\_temps.py              |       66 |        0 |    100% |           |
| custom\_components/roommind/managers/residual\_heat\_tracker.py    |      209 |        4 |     98% |138, 141, 260, 290 |
| custom\_components/roommind/managers/room\_climate.py              |       90 |        3 |     97% |119, 121, 134 |
| custom\_components/roommind/managers/start\_power\_learner.py      |       62 |        1 |     98% |       101 |
| custom\_components/roommind/managers/valve\_manager.py             |      132 |        1 |     99% |       238 |
| custom\_components/roommind/managers/weather\_manager.py           |       59 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_impact\_manager.py    |       17 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_manager.py            |      127 |        3 |     98% |   186-188 |
| custom\_components/roommind/repairs.py                             |       42 |        1 |     98% |        54 |
| custom\_components/roommind/select.py                              |       83 |       14 |     83% |     27-43 |
| custom\_components/roommind/sensor.py                              |      238 |       10 |     96% |76, 301-302, 306-307, 311-312, 420, 440-441 |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      348 |       37 |     89% |58, 62-63, 71-72, 87, 128, 168-180, 255, 260, 605-606, 608-609, 611-612, 618-630, 682-690 |
| custom\_components/roommind/services/analytics\_stats.py           |      207 |        4 |     98% |87, 116, 124, 166 |
| custom\_components/roommind/services/control\_preview.py           |       55 |        2 |     96% |    24, 42 |
| custom\_components/roommind/services/heating\_cost.py              |       29 |        0 |    100% |           |
| custom\_components/roommind/services/heating\_report.py            |      133 |        2 |     98% |   254-255 |
| custom\_components/roommind/services/model\_backtest.py            |       70 |        0 |    100% |           |
| custom\_components/roommind/store.py                               |      217 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      151 |        3 |     98% |32, 162-163 |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       15 |        1 |     93% |        25 |
| custom\_components/roommind/utils/climate\_commands.py             |       32 |        0 |    100% |           |
| custom\_components/roommind/utils/comfort\_insights.py             |       82 |        0 |    100% |           |
| custom\_components/roommind/utils/dehumidifier\_forecast.py        |       25 |        0 |    100% |           |
| custom\_components/roommind/utils/device\_utils.py                 |      152 |        0 |    100% |           |
| custom\_components/roommind/utils/heat\_source\_choice.py          |       21 |        0 |    100% |           |
| custom\_components/roommind/utils/history\_store.py                |      193 |        2 |     99% |  260, 380 |
| custom\_components/roommind/utils/humidity\_targets.py             |       38 |        0 |    100% |           |
| custom\_components/roommind/utils/mold\_utils.py                   |       76 |        4 |     95% |175-176, 179-180 |
| custom\_components/roommind/utils/night\_mode.py                   |       40 |        1 |     98% |        21 |
| custom\_components/roommind/utils/notification\_utils.py           |       85 |        2 |     98% |  162, 165 |
| custom\_components/roommind/utils/presence\_utils.py               |       42 |        0 |    100% |           |
| custom\_components/roommind/utils/room\_insights.py                |       44 |        5 |     89% |25, 53, 59, 61, 63 |
| custom\_components/roommind/utils/schedule\_utils.py               |      155 |        0 |    100% |           |
| custom\_components/roommind/utils/sensor\_utils.py                 |       36 |        2 |     94% |    20, 35 |
| custom\_components/roommind/utils/temp\_utils.py                   |       67 |        9 |     87% |72-73, 84, 111-112, 118-121 |
| custom\_components/roommind/websocket\_api.py                      |      515 |       16 |     97% |386, 400, 877-880, 912-913, 1218-1223, 1376-1377, 1551-1552, 1616-1617 |
| **TOTAL**                                                          | **14586** |  **612** | **96%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/giuseppe99barchetta/roommind/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/giuseppe99barchetta/roommind/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fgiuseppe99barchetta%2Froommind%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.