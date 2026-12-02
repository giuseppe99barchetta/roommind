# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      171 |       53 |     69% |54-57, 120-121, 127-165, 187-210, 241, 245-249, 260-261, 279-280 |
| custom\_components/roommind/binary\_sensor.py                      |      129 |        1 |     99% |        92 |
| custom\_components/roommind/climate.py                             |      624 |       81 |     87% |189, 360, 373, 379-383, 409, 411, 448, 455, 466, 488-490, 492-494, 504-506, 520-535, 548, 552, 556, 560, 564, 571, 588, 595, 598, 600, 606, 608, 653-654, 658, 663, 665, 734, 736, 790-791, 793, 823-834, 842, 845, 852, 862, 881, 886, 896-904, 907-912, 915, 921, 924-925, 968, 972-974, 981 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      192 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/adaptive\_fan.py               |       61 |        4 |     93% |67, 71, 89-90 |
| custom\_components/roommind/control/analytics\_simulator.py        |      208 |        2 |     99% |    53, 85 |
| custom\_components/roommind/control/direct\_valve.py               |      130 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1166 |       58 |     95% |218-219, 225-226, 238-248, 564-566, 584-585, 620-623, 634-641, 654-655, 960, 1110-1112, 1118-1119, 1151, 1457-1458, 1504, 1629, 1713, 1726-1740, 1906-1907, 1913, 2403, 2405, 2420, 2425, 2430, 2520-2522 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      326 |        0 |    100% |           |
| custom\_components/roommind/control/residual\_heat.py              |       41 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       81 |        1 |     99% |        72 |
| custom\_components/roommind/control/thermal\_model.py              |      494 |       14 |     97% |942-957, 1201-1205 |
| custom\_components/roommind/coordinator.py                         |     2716 |      178 |     93% |207-208, 389, 678-679, 692-693, 717-718, 975-976, 1033-1034, 1059-1060, 1400, 1434, 1445, 1474, 1476, 1479-1489, 1540, 1576, 1599-1600, 1613-1614, 1762, 1767, 1829, 2037-2038, 2113-2116, 2212, 2228-2229, 2671-2673, 2713, 2813, 2836, 2851, 2875, 2883, 2902, 2918, 2924, 2934, 2940-2941, 2954, 2971, 3160, 3518-3519, 3527-3529, 3531, 3533, 3535-3536, 3538, 3611-3613, 3620-3630, 3632, 3671, 3688, 3690, 3704-3705, 3775, 3977, 4025, 4043, 4091, 4197-4198, 4230-4231, 4305, 4353, 4644, 4658-4659, 4685, 4702-4703, 4712, 4844, 4846, 5090, 5097-5100, 5103-5111, 5117-5124, 5130-5133, 5141-5144, 5158-5161, 5217, 5220-5226, 5230-5233, 5382, 5390, 5392, 5394, 5426, 5435, 5461, 5489, 5494, 5496, 5499, 5502, 5547, 5561, 5596, 5598, 5601, 5604, 5619, 5622-5623, 5640, 5750, 5799-5800, 5815-5820, 5837-5838 |
| custom\_components/roommind/device\_hold\_services.py              |       38 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      235 |        3 |     99% |105, 108, 120 |
| custom\_components/roommind/fan.py                                 |       82 |       13 |     84% |77-78, 92, 109-113, 116-117, 121-122, 125 |
| custom\_components/roommind/humidifier.py                          |       66 |        6 |     91% |74, 79-80, 100, 103-104 |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      128 |        0 |    100% |           |
| custom\_components/roommind/managers/boiler\_manager.py            |      420 |       15 |     96% |314, 340, 342, 352-353, 358, 394, 420-421, 440-442, 455-456, 624 |
| custom\_components/roommind/managers/cold\_room\_manager.py        |       46 |        0 |    100% |           |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      220 |        4 |     98% |141, 160, 168, 269 |
| custom\_components/roommind/managers/cover\_manager.py             |      197 |        0 |    100% |           |
| custom\_components/roommind/managers/cover\_orchestrator.py        |      165 |        1 |     99% |       176 |
| custom\_components/roommind/managers/dehumidifier\_manager.py      |      515 |        8 |     98% |179, 335-336, 459-460, 562, 579-580 |
| custom\_components/roommind/managers/device\_hold\_manager.py      |      125 |        0 |    100% |           |
| custom\_components/roommind/managers/ekf\_training\_manager.py     |       63 |        0 |    100% |           |
| custom\_components/roommind/managers/energy\_manager.py            |      377 |        5 |     99% |73, 222, 285, 336, 343 |
| custom\_components/roommind/managers/head\_offset\_tracker.py      |      191 |        1 |     99% |       308 |
| custom\_components/roommind/managers/heat\_source\_orchestrator.py |      171 |        7 |     96% |95, 99, 102, 106, 121, 133, 306 |
| custom\_components/roommind/managers/heating\_stats.py             |      165 |        0 |    100% |           |
| custom\_components/roommind/managers/model\_inputs.py              |       42 |        0 |    100% |           |
| custom\_components/roommind/managers/mold\_manager.py              |      188 |        2 |     99% |     82-83 |
| custom\_components/roommind/managers/pending\_shutdowns.py         |       64 |        1 |     98% |        56 |
| custom\_components/roommind/managers/power\_budget\_manager.py     |      319 |        4 |     99% |338, 385-386, 433 |
| custom\_components/roommind/managers/recent\_temps.py              |       66 |        0 |    100% |           |
| custom\_components/roommind/managers/residual\_heat\_tracker.py    |      209 |        4 |     98% |138, 141, 260, 290 |
| custom\_components/roommind/managers/room\_climate.py              |       90 |        3 |     97% |119, 121, 134 |
| custom\_components/roommind/managers/start\_power\_learner.py      |       47 |        1 |     98% |        66 |
| custom\_components/roommind/managers/valve\_manager.py             |      132 |        1 |     99% |       238 |
| custom\_components/roommind/managers/weather\_manager.py           |       59 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_impact\_manager.py    |       17 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_manager.py            |      127 |        3 |     98% |   186-188 |
| custom\_components/roommind/repairs.py                             |       42 |        1 |     98% |        54 |
| custom\_components/roommind/select.py                              |       41 |       10 |     76% |     23-34 |
| custom\_components/roommind/sensor.py                              |      238 |       10 |     96% |76, 301-302, 306-307, 311-312, 420, 440-441 |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      348 |       37 |     89% |58, 62-63, 71-72, 87, 128, 168-180, 255, 260, 605-606, 608-609, 611-612, 618-630, 682-690 |
| custom\_components/roommind/services/analytics\_stats.py           |      207 |        4 |     98% |87, 116, 124, 166 |
| custom\_components/roommind/services/control\_preview.py           |       40 |        3 |     92% |24, 41, 54 |
| custom\_components/roommind/services/heating\_cost.py              |       29 |        0 |    100% |           |
| custom\_components/roommind/services/heating\_report.py            |      133 |        2 |     98% |   254-255 |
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
| custom\_components/roommind/websocket\_api.py                      |      497 |       14 |     97% |382, 396, 871-874, 906-907, 1210-1215, 1368-1369, 1543-1544 |
| **TOTAL**                                                          | **14003** |  **595** | **96%** |           |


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