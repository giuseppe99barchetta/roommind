# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      168 |       53 |     68% |53-56, 117-118, 124-162, 183-206, 237, 241-245, 256-257, 275-276 |
| custom\_components/roommind/binary\_sensor.py                      |      129 |        1 |     99% |        92 |
| custom\_components/roommind/climate.py                             |      624 |       81 |     87% |189, 360, 373, 379-383, 409, 411, 448, 455, 466, 488-490, 492-494, 504-506, 520-535, 548, 552, 556, 560, 564, 571, 588, 595, 598, 600, 606, 608, 653-654, 658, 663, 665, 734, 736, 790-791, 793, 823-834, 842, 845, 852, 862, 881, 886, 896-904, 907-912, 915, 921, 924-925, 968, 972-974, 981 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      184 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/adaptive\_fan.py               |       61 |        4 |     93% |67, 71, 89-90 |
| custom\_components/roommind/control/analytics\_simulator.py        |      208 |        2 |     99% |    53, 85 |
| custom\_components/roommind/control/direct\_valve.py               |      130 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1166 |       58 |     95% |218-219, 225-226, 238-248, 564-566, 584-585, 620-623, 634-641, 654-655, 960, 1110-1112, 1118-1119, 1151, 1455-1456, 1502, 1627, 1711, 1724-1738, 1900-1901, 1907, 2395, 2397, 2412, 2417, 2422, 2512-2514 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      326 |        0 |    100% |           |
| custom\_components/roommind/control/residual\_heat.py              |       41 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       81 |        1 |     99% |        72 |
| custom\_components/roommind/control/thermal\_model.py              |      494 |       15 |     97% |411, 942-957, 1201-1205 |
| custom\_components/roommind/coordinator.py                         |     2482 |      167 |     93% |186-187, 334, 608-609, 622-623, 866-867, 924-925, 1203, 1205, 1208-1218, 1354, 1359, 1421, 1629-1630, 1705-1708, 1804, 1820-1821, 2212-2214, 2254, 2353, 2378, 2393, 2417, 2425, 2446, 2462, 2470, 2480, 2486-2487, 2500, 2517, 2706, 3064-3065, 3073-3075, 3077, 3079, 3081-3082, 3084, 3102, 3159-3161, 3168-3178, 3180, 3219, 3236, 3238, 3252-3253, 3323, 3525, 3573, 3591, 3639, 3745-3746, 3778-3779, 3853, 3901, 4192, 4206-4207, 4233, 4250-4251, 4260, 4392, 4394, 4638, 4645-4648, 4651-4659, 4665-4672, 4678-4681, 4689-4692, 4706-4709, 4765, 4768-4774, 4778-4781, 4928, 4936, 4938, 4940, 4972, 4981, 5005, 5007, 5035, 5040, 5042, 5045, 5048, 5093, 5107, 5142, 5144, 5147, 5150, 5165, 5168-5169, 5186, 5296, 5345-5346, 5361-5366, 5383-5384 |
| custom\_components/roommind/device\_hold\_services.py              |       38 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      235 |        3 |     99% |105, 108, 120 |
| custom\_components/roommind/fan.py                                 |       82 |       13 |     84% |77-78, 92, 109-113, 116-117, 121-122, 125 |
| custom\_components/roommind/humidifier.py                          |       66 |        6 |     91% |74, 79-80, 100, 103-104 |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      128 |        0 |    100% |           |
| custom\_components/roommind/managers/boiler\_manager.py            |      389 |       15 |     96% |261, 285, 287, 297-298, 303, 339, 365-366, 385-387, 400-401, 563 |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      180 |        2 |     99% |  127, 209 |
| custom\_components/roommind/managers/cover\_manager.py             |      197 |        0 |    100% |           |
| custom\_components/roommind/managers/cover\_orchestrator.py        |      165 |        1 |     99% |       176 |
| custom\_components/roommind/managers/dehumidifier\_manager.py      |      499 |        9 |     98% |177, 330-331, 454-455, 555, 566-567, 705 |
| custom\_components/roommind/managers/device\_hold\_manager.py      |      125 |        0 |    100% |           |
| custom\_components/roommind/managers/ekf\_training\_manager.py     |       63 |        0 |    100% |           |
| custom\_components/roommind/managers/energy\_manager.py            |      377 |        5 |     99% |73, 222, 285, 336, 343 |
| custom\_components/roommind/managers/head\_offset\_tracker.py      |      191 |        1 |     99% |       308 |
| custom\_components/roommind/managers/heat\_source\_orchestrator.py |      164 |        7 |     96% |95, 99, 102, 106, 121, 133, 292 |
| custom\_components/roommind/managers/model\_inputs.py              |       42 |        0 |    100% |           |
| custom\_components/roommind/managers/mold\_manager.py              |      188 |        2 |     99% |     82-83 |
| custom\_components/roommind/managers/pending\_shutdowns.py         |       64 |        1 |     98% |        56 |
| custom\_components/roommind/managers/power\_budget\_manager.py     |      297 |        4 |     99% |324, 352-353, 394 |
| custom\_components/roommind/managers/recent\_temps.py              |       66 |        0 |    100% |           |
| custom\_components/roommind/managers/residual\_heat\_tracker.py    |      209 |        4 |     98% |138, 141, 260, 290 |
| custom\_components/roommind/managers/room\_climate.py              |       90 |        3 |     97% |119, 121, 134 |
| custom\_components/roommind/managers/valve\_manager.py             |      132 |        1 |     99% |       238 |
| custom\_components/roommind/managers/weather\_manager.py           |       59 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_impact\_manager.py    |       17 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_manager.py            |      127 |        3 |     98% |   186-188 |
| custom\_components/roommind/repairs.py                             |       38 |        1 |     97% |        54 |
| custom\_components/roommind/select.py                              |       41 |       10 |     76% |     23-34 |
| custom\_components/roommind/sensor.py                              |      238 |       10 |     96% |76, 301-302, 306-307, 311-312, 420, 440-441 |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      348 |       37 |     89% |58, 62-63, 71-72, 87, 128, 168-180, 255, 260, 605-606, 608-609, 611-612, 618-630, 682-690 |
| custom\_components/roommind/services/analytics\_stats.py           |      207 |        4 |     98% |87, 116, 124, 166 |
| custom\_components/roommind/services/control\_preview.py           |       40 |        3 |     92% |24, 41, 54 |
| custom\_components/roommind/services/model\_backtest.py            |       70 |        0 |    100% |           |
| custom\_components/roommind/store.py                               |      217 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      151 |        3 |     98% |32, 162-163 |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       15 |        1 |     93% |        25 |
| custom\_components/roommind/utils/climate\_commands.py             |       26 |        0 |    100% |           |
| custom\_components/roommind/utils/comfort\_insights.py             |       82 |        0 |    100% |           |
| custom\_components/roommind/utils/dehumidifier\_forecast.py        |       25 |        0 |    100% |           |
| custom\_components/roommind/utils/device\_utils.py                 |      152 |        0 |    100% |           |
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
| custom\_components/roommind/websocket\_api.py                      |      475 |       12 |     97% |363, 377, 848-851, 883-884, 1172-1177, 1458-1459 |
| **TOTAL**                                                          | **13196** |  **579** | **96%** |           |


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