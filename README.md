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
| custom\_components/roommind/control/direct\_valve.py               |      133 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1175 |       55 |     95% |222-223, 229-230, 242-252, 571-573, 591-592, 640-643, 654-661, 674-675, 980, 1131-1133, 1139-1140, 1172, 1478-1479, 1525, 1650, 1736, 1749-1763, 1941-1942, 1948, 2438, 2440, 2455, 2460, 2465 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      326 |        0 |    100% |           |
| custom\_components/roommind/control/residual\_heat.py              |       41 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       81 |        1 |     99% |        72 |
| custom\_components/roommind/control/source\_response.py            |      129 |        0 |    100% |           |
| custom\_components/roommind/control/thermal\_model.py              |      611 |       22 |     96% |59, 66, 75, 1089-1104, 1318-1322, 1400-1404 |
| custom\_components/roommind/coordinator.py                         |     3316 |      186 |     94% |250-251, 436, 759-760, 773-774, 802-803, 1084-1085, 1142-1143, 1168-1169, 1536, 1570, 1581, 1610, 1612, 1615-1625, 1676, 1735, 1758-1759, 1772-1773, 1871, 1888, 1904, 2165, 2239-2240, 2451, 2456, 2518, 2730-2731, 2808-2809, 2910, 2926-2927, 3557-3559, 3599, 3707, 3730, 3745, 3769, 3777, 3796, 3815, 3821, 3831, 3837-3838, 3851, 3868, 4097, 4495-4496, 4504-4506, 4508, 4510, 4512-4513, 4515, 4588-4590, 4599, 4650, 4667, 4669, 4683-4685, 4694, 4701, 4720-4721, 4791, 5072, 5120, 5138, 5188, 5294-5295, 5328-5329, 5403, 5451, 5776, 5790-5791, 5817, 5834-5835, 5844, 5990, 5992, 6236, 6243-6246, 6249-6257, 6263-6270, 6276-6279, 6287-6290, 6308-6311, 6315-6318, 6374, 6377-6383, 6387-6390, 6554, 6562, 6564, 6566, 6598, 6602-6603, 6612, 6666, 6671, 6673, 6676, 6679, 6725, 6739, 6774, 6776, 6779, 6782, 6797, 6800-6801, 6818, 6928, 6977-6978, 6993-6998, 7015-7016 |
| custom\_components/roommind/device\_hold\_services.py              |       38 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      239 |        3 |     99% |111, 114, 126 |
| custom\_components/roommind/fan.py                                 |       82 |       13 |     84% |77-78, 92, 109-113, 116-117, 121-122, 125 |
| custom\_components/roommind/heat\_source\_services.py              |       18 |        5 |     72% |     33-37 |
| custom\_components/roommind/humidifier.py                          |       66 |        6 |     91% |74, 79-80, 100, 103-104 |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      128 |        0 |    100% |           |
| custom\_components/roommind/managers/boiler\_manager.py            |      480 |       15 |     97% |355, 381, 383, 393-394, 399, 435, 461-462, 481-483, 496-497, 747 |
| custom\_components/roommind/managers/cold\_room\_manager.py        |       46 |        0 |    100% |           |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      358 |        8 |     98% |121, 182, 207, 266-267, 331, 339, 449 |
| custom\_components/roommind/managers/cover\_manager.py             |      197 |        0 |    100% |           |
| custom\_components/roommind/managers/cover\_orchestrator.py        |      165 |        1 |     99% |       176 |
| custom\_components/roommind/managers/dehumidifier\_manager.py      |      517 |        8 |     98% |179, 335-336, 459-460, 562, 579-580 |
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
| custom\_components/roommind/managers/window\_manager.py            |      188 |        3 |     98% |   275-277 |
| custom\_components/roommind/repairs.py                             |       42 |        1 |     98% |        54 |
| custom\_components/roommind/select.py                              |       83 |       14 |     83% |     27-43 |
| custom\_components/roommind/sensor.py                              |      239 |       10 |     96% |76, 309-310, 314-315, 319-320, 428, 448-449 |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      351 |       38 |     89% |58, 62-63, 71-72, 87, 128, 168-180, 255, 260, 480, 608-609, 611-612, 614-615, 621-633, 685-693 |
| custom\_components/roommind/services/analytics\_stats.py           |      207 |        4 |     98% |87, 116, 124, 166 |
| custom\_components/roommind/services/control\_preview.py           |       56 |        2 |     96% |    24, 42 |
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
| custom\_components/roommind/utils/privacy.py                       |       10 |        0 |    100% |           |
| custom\_components/roommind/utils/room\_insights.py                |       46 |        4 |     91% |25, 55, 61, 63 |
| custom\_components/roommind/utils/schedule\_utils.py               |      155 |        0 |    100% |           |
| custom\_components/roommind/utils/sensor\_utils.py                 |       41 |        2 |     95% |    21, 36 |
| custom\_components/roommind/utils/temp\_utils.py                   |       69 |        9 |     87% |74-75, 86, 113-114, 120-123 |
| custom\_components/roommind/websocket\_api.py                      |      541 |       18 |     97% |395, 409, 911-914, 946-947, 1252-1257, 1413-1414, 1567-1568, 1617-1618, 1682-1683 |
| **TOTAL**                                                          | **15674** |  **616** | **96%** |           |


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