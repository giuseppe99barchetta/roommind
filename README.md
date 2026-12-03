# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      173 |       53 |     69% |56-59, 122-123, 129-167, 189-212, 243, 247-251, 262-263, 281-282 |
| custom\_components/roommind/binary\_sensor.py                      |      129 |        1 |     99% |        92 |
| custom\_components/roommind/climate.py                             |      654 |       78 |     88% |190, 370, 383, 389-393, 419, 421, 458, 465, 476, 498-500, 502-504, 514-516, 530-545, 558, 562, 566, 570, 574, 581, 598, 605, 608, 610, 616, 618, 663-664, 668, 673, 675, 748, 750, 807-808, 810, 840-851, 859, 862, 870, 883, 920, 925, 935-943, 946-951, 954, 960, 963-964, 1007, 1030 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      222 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/adaptive\_fan.py               |       61 |        4 |     93% |67, 71, 89-90 |
| custom\_components/roommind/control/analytics\_simulator.py        |      208 |        2 |     99% |    53, 85 |
| custom\_components/roommind/control/direct\_valve.py               |      130 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1173 |       55 |     95% |222-223, 229-230, 242-252, 571-573, 591-592, 640-643, 654-661, 674-675, 980, 1131-1133, 1139-1140, 1172, 1478-1479, 1525, 1650, 1734, 1747-1761, 1927-1928, 1934, 2424, 2426, 2441, 2446, 2451 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      326 |        0 |    100% |           |
| custom\_components/roommind/control/residual\_heat.py              |       41 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       81 |        1 |     99% |        72 |
| custom\_components/roommind/control/source\_response.py            |      129 |        0 |    100% |           |
| custom\_components/roommind/control/thermal\_model.py              |      572 |       19 |     97% |1042-1057, 1271-1275, 1353-1357 |
| custom\_components/roommind/coordinator.py                         |     3223 |      193 |     94% |244-245, 429, 748-749, 762-763, 791-792, 1073-1074, 1131-1132, 1157-1158, 1504, 1538, 1549, 1578, 1580, 1583-1593, 1644, 1703, 1726-1727, 1740-1741, 1839, 1856, 1872, 2133, 2207-2208, 2414, 2419, 2481, 2693-2694, 2769-2772, 2870, 2886-2887, 3515-3517, 3557, 3659, 3682, 3697, 3721, 3729, 3748, 3767, 3773, 3783, 3789-3790, 3803, 3820, 4025, 4421-4422, 4430-4432, 4434, 4436, 4438-4439, 4441, 4514-4516, 4523-4533, 4535, 4576, 4593, 4595, 4609-4611, 4620, 4627, 4646-4647, 4717, 4920, 4968, 4986, 5034, 5140-5141, 5174-5175, 5249, 5297, 5619, 5633-5634, 5660, 5677-5678, 5687, 5819, 5821, 6065, 6072-6075, 6078-6086, 6092-6099, 6105-6108, 6116-6119, 6137-6140, 6144-6147, 6203, 6206-6212, 6216-6219, 6380, 6388, 6390, 6392, 6424, 6428-6429, 6438, 6492, 6497, 6499, 6502, 6505, 6551, 6565, 6600, 6602, 6605, 6608, 6623, 6626-6627, 6644, 6754, 6803-6804, 6819-6824, 6841-6842 |
| custom\_components/roommind/device\_hold\_services.py              |       38 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      236 |        3 |     99% |112, 115, 127 |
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
| custom\_components/roommind/managers/ekf\_training\_manager.py     |       70 |        0 |    100% |           |
| custom\_components/roommind/managers/energy\_manager.py            |      377 |        5 |     99% |73, 222, 285, 336, 343 |
| custom\_components/roommind/managers/head\_offset\_tracker.py      |      202 |        1 |     99% |       328 |
| custom\_components/roommind/managers/heat\_source\_orchestrator.py |      171 |        6 |     96% |95, 99, 102, 106, 121, 133 |
| custom\_components/roommind/managers/heating\_stats.py             |      165 |        0 |    100% |           |
| custom\_components/roommind/managers/model\_inputs.py              |       42 |        0 |    100% |           |
| custom\_components/roommind/managers/mold\_manager.py              |      203 |        0 |    100% |           |
| custom\_components/roommind/managers/pending\_shutdowns.py         |       64 |        1 |     98% |        56 |
| custom\_components/roommind/managers/power\_budget\_manager.py     |      368 |        2 |     99% |   394-395 |
| custom\_components/roommind/managers/recent\_temps.py              |       66 |        0 |    100% |           |
| custom\_components/roommind/managers/residual\_heat\_tracker.py    |      209 |        4 |     98% |138, 141, 260, 290 |
| custom\_components/roommind/managers/room\_climate.py              |      106 |        3 |     97% |137, 139, 152 |
| custom\_components/roommind/managers/start\_power\_learner.py      |       62 |        1 |     98% |       101 |
| custom\_components/roommind/managers/valve\_manager.py             |      132 |        1 |     99% |       238 |
| custom\_components/roommind/managers/weather\_manager.py           |       59 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_impact\_manager.py    |       17 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_manager.py            |      127 |        3 |     98% |   186-188 |
| custom\_components/roommind/repairs.py                             |       42 |        1 |     98% |        54 |
| custom\_components/roommind/select.py                              |       83 |       14 |     83% |     27-43 |
| custom\_components/roommind/sensor.py                              |      239 |       10 |     96% |76, 308-309, 313-314, 318-319, 427, 447-448 |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      351 |       38 |     89% |58, 62-63, 71-72, 87, 128, 168-180, 255, 260, 480, 608-609, 611-612, 614-615, 621-633, 685-693 |
| custom\_components/roommind/services/analytics\_stats.py           |      207 |        4 |     98% |87, 116, 124, 166 |
| custom\_components/roommind/services/control\_preview.py           |       55 |        2 |     96% |    24, 42 |
| custom\_components/roommind/services/heating\_cost.py              |       29 |        0 |    100% |           |
| custom\_components/roommind/services/heating\_report.py            |      133 |        2 |     98% |   254-255 |
| custom\_components/roommind/services/model\_backtest.py            |       70 |        0 |    100% |           |
| custom\_components/roommind/store.py                               |      219 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      151 |        3 |     98% |32, 162-163 |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       15 |        1 |     93% |        25 |
| custom\_components/roommind/utils/climate\_commands.py             |       32 |        0 |    100% |           |
| custom\_components/roommind/utils/comfort\_insights.py             |      158 |        0 |    100% |           |
| custom\_components/roommind/utils/dehumidifier\_forecast.py        |       25 |        0 |    100% |           |
| custom\_components/roommind/utils/device\_utils.py                 |      152 |        0 |    100% |           |
| custom\_components/roommind/utils/heat\_source\_choice.py          |       21 |        0 |    100% |           |
| custom\_components/roommind/utils/heat\_source\_strategy.py        |       82 |        1 |     99% |       155 |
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
| custom\_components/roommind/websocket\_api.py                      |      531 |       18 |     97% |394, 408, 903-906, 938-939, 1244-1249, 1402-1403, 1553-1554, 1602-1603, 1667-1668 |
| **TOTAL**                                                          | **15344** |  **622** | **96%** |           |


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