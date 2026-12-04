# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      175 |       53 |     70% |57-60, 123-124, 130-168, 191-214, 245, 249-253, 264-265, 283-284 |
| custom\_components/roommind/binary\_sensor.py                      |      129 |        1 |     99% |        92 |
| custom\_components/roommind/climate.py                             |      653 |       77 |     88% |190, 370, 383, 389-393, 419, 421, 458, 465, 476, 498-500, 502-504, 514-516, 530-545, 558, 562, 566, 570, 574, 581, 598, 605, 608, 610, 616, 618, 663-664, 668, 673, 675, 748, 750, 807-808, 810, 840-851, 859, 862, 870, 883, 920, 932-940, 943-948, 951, 957, 960-961, 1004, 1027 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      222 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/adaptive\_fan.py               |       61 |        4 |     93% |67, 71, 89-90 |
| custom\_components/roommind/control/analytics\_simulator.py        |      210 |        2 |     99% |    55, 87 |
| custom\_components/roommind/control/direct\_valve.py               |      130 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1175 |       55 |     95% |222-223, 229-230, 242-252, 571-573, 591-592, 640-643, 654-661, 674-675, 980, 1131-1133, 1139-1140, 1172, 1478-1479, 1525, 1650, 1736, 1749-1763, 1929-1930, 1936, 2426, 2428, 2443, 2448, 2453 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      326 |        0 |    100% |           |
| custom\_components/roommind/control/residual\_heat.py              |       41 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       81 |        1 |     99% |        72 |
| custom\_components/roommind/control/source\_response.py            |      129 |        0 |    100% |           |
| custom\_components/roommind/control/thermal\_model.py              |      611 |       22 |     96% |59, 66, 75, 1089-1104, 1318-1322, 1400-1404 |
| custom\_components/roommind/coordinator.py                         |     3285 |      188 |     94% |244-245, 430, 749-750, 763-764, 792-793, 1074-1075, 1132-1133, 1158-1159, 1525, 1559, 1570, 1599, 1601, 1604-1614, 1665, 1724, 1747-1748, 1761-1762, 1860, 1877, 1893, 2154, 2228-2229, 2435, 2440, 2502, 2714-2715, 2790-2793, 2891, 2907-2908, 3538-3540, 3580, 3682, 3705, 3720, 3744, 3752, 3771, 3790, 3796, 3806, 3812-3813, 3826, 3843, 4067, 4463-4464, 4472-4474, 4476, 4478, 4480-4481, 4483, 4556-4558, 4567, 4618, 4635, 4637, 4651-4653, 4662, 4669, 4688-4689, 4759, 5032, 5080, 5098, 5148, 5254-5255, 5288-5289, 5363, 5411, 5733, 5747-5748, 5774, 5791-5792, 5801, 5933, 5935, 6179, 6186-6189, 6192-6200, 6206-6213, 6219-6222, 6230-6233, 6251-6254, 6258-6261, 6317, 6320-6326, 6330-6333, 6497, 6505, 6507, 6509, 6541, 6545-6546, 6555, 6609, 6614, 6616, 6619, 6622, 6668, 6682, 6717, 6719, 6722, 6725, 6740, 6743-6744, 6761, 6871, 6920-6921, 6936-6941, 6958-6959 |
| custom\_components/roommind/device\_hold\_services.py              |       38 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      236 |        3 |     99% |112, 115, 127 |
| custom\_components/roommind/fan.py                                 |       82 |       13 |     84% |77-78, 92, 109-113, 116-117, 121-122, 125 |
| custom\_components/roommind/heat\_source\_services.py              |       18 |        5 |     72% |     33-37 |
| custom\_components/roommind/humidifier.py                          |       66 |        6 |     91% |74, 79-80, 100, 103-104 |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      128 |        0 |    100% |           |
| custom\_components/roommind/managers/boiler\_manager.py            |      448 |       15 |     97% |329, 355, 357, 367-368, 373, 409, 435-436, 455-457, 470-471, 669 |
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
| custom\_components/roommind/managers/weather\_manager.py           |       65 |        0 |    100% |           |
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
| custom\_components/roommind/store.py                               |      221 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      151 |        3 |     98% |32, 162-163 |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       15 |        1 |     93% |        25 |
| custom\_components/roommind/utils/climate\_commands.py             |       47 |        0 |    100% |           |
| custom\_components/roommind/utils/comfort\_insights.py             |      158 |        0 |    100% |           |
| custom\_components/roommind/utils/dehumidifier\_forecast.py        |       25 |        0 |    100% |           |
| custom\_components/roommind/utils/device\_utils.py                 |      152 |        0 |    100% |           |
| custom\_components/roommind/utils/heat\_source\_choice.py          |       21 |        0 |    100% |           |
| custom\_components/roommind/utils/heat\_source\_strategy.py        |       82 |        1 |     99% |       155 |
| custom\_components/roommind/utils/history\_store.py                |      210 |        2 |     99% |  285, 407 |
| custom\_components/roommind/utils/humidity\_targets.py             |       38 |        0 |    100% |           |
| custom\_components/roommind/utils/mold\_utils.py                   |       76 |        4 |     95% |175-176, 179-180 |
| custom\_components/roommind/utils/night\_mode.py                   |       40 |        1 |     98% |        21 |
| custom\_components/roommind/utils/notification\_utils.py           |       85 |        2 |     98% |  162, 165 |
| custom\_components/roommind/utils/presence\_utils.py               |       42 |        0 |    100% |           |
| custom\_components/roommind/utils/room\_insights.py                |       44 |        5 |     89% |25, 53, 59, 61, 63 |
| custom\_components/roommind/utils/schedule\_utils.py               |      155 |        0 |    100% |           |
| custom\_components/roommind/utils/sensor\_utils.py                 |       41 |        2 |     95% |    21, 36 |
| custom\_components/roommind/utils/temp\_utils.py                   |       69 |        9 |     87% |74-75, 86, 113-114, 120-123 |
| custom\_components/roommind/websocket\_api.py                      |      541 |       18 |     97% |395, 409, 910-913, 945-946, 1251-1256, 1412-1413, 1566-1567, 1616-1617, 1681-1682 |
| **TOTAL**                                                          | **15529** |  **619** | **96%** |           |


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