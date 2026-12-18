# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/giuseppe99barchetta/roommind/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                               |    Stmts |     Miss |   Cover |   Missing |
|------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| custom\_components/roommind/\_\_init\_\_.py                        |      175 |       53 |     70% |57-60, 123-124, 130-168, 191-214, 245, 249-253, 264-265, 283-284 |
| custom\_components/roommind/binary\_sensor.py                      |      155 |        4 |     97% |99, 135, 139, 150 |
| custom\_components/roommind/climate.py                             |      655 |       77 |     88% |191, 371, 384, 390-394, 420, 422, 459, 466, 477, 499-501, 503-505, 515-517, 531-546, 561, 565, 569, 573, 577, 584, 601, 608, 611, 613, 619, 621, 666-667, 671, 676, 678, 751, 753, 810-811, 813, 843-854, 862, 865, 873, 886, 923, 935-943, 946-951, 954, 960, 963-964, 1007, 1030 |
| custom\_components/roommind/config\_flow.py                        |       11 |       11 |      0% |      3-23 |
| custom\_components/roommind/const.py                               |      235 |        0 |    100% |           |
| custom\_components/roommind/control/\_\_init\_\_.py                |        0 |        0 |    100% |           |
| custom\_components/roommind/control/adaptive\_comfort.py           |       68 |        0 |    100% |           |
| custom\_components/roommind/control/adaptive\_fan.py               |       61 |        4 |     93% |67, 71, 89-90 |
| custom\_components/roommind/control/analytics\_simulator.py        |      210 |        2 |     99% |    55, 87 |
| custom\_components/roommind/control/direct\_valve.py               |      133 |        0 |    100% |           |
| custom\_components/roommind/control/mpc\_controller.py             |     1175 |       55 |     95% |222-223, 229-230, 242-252, 571-573, 591-592, 640-643, 654-661, 674-675, 980, 1131-1133, 1139-1140, 1172, 1478-1479, 1525, 1650, 1736, 1749-1763, 1941-1942, 1948, 2438, 2440, 2455, 2460, 2465 |
| custom\_components/roommind/control/mpc\_optimizer.py              |      326 |        0 |    100% |           |
| custom\_components/roommind/control/residual\_heat.py              |       41 |        0 |    100% |           |
| custom\_components/roommind/control/solar.py                       |       85 |        1 |     99% |        72 |
| custom\_components/roommind/control/source\_response.py            |      129 |        0 |    100% |           |
| custom\_components/roommind/control/thermal\_model.py              |      611 |       22 |     96% |59, 66, 75, 1089-1104, 1318-1322, 1400-1404 |
| custom\_components/roommind/coordinator.py                         |     3478 |      189 |     95% |256-257, 457, 794-795, 808-809, 837-838, 1125-1126, 1183-1184, 1209, 1211-1212, 1580, 1614, 1625, 1649, 1658-1659, 1772, 1774, 1777-1787, 1838, 1897, 1920-1921, 1934-1935, 2033, 2050, 2066, 2327, 2407-2408, 2619, 2624, 2686, 2898-2899, 2979-2980, 3108, 3124-3125, 3755-3757, 3797, 3905, 3928, 3943, 3967, 3975, 3994, 4013, 4019, 4029, 4035-4036, 4049, 4066, 4302, 4702-4703, 4711-4713, 4715, 4717, 4719-4720, 4722, 4795-4797, 4857, 4874, 4876, 4890-4892, 4901, 4908, 4927-4928, 4998, 5282, 5330, 5348, 5398, 5504-5505, 5538-5539, 5613, 5661, 5986, 6000-6001, 6027, 6044-6045, 6054, 6225, 6227, 6379-6380, 6489, 6496-6499, 6502-6510, 6516-6523, 6529-6532, 6540-6543, 6561-6564, 6568-6571, 6627, 6630-6636, 6640-6643, 6843, 6851, 6853, 6855, 6887, 6891-6892, 6901, 6955, 6960, 6962, 6965, 6968, 7017, 7031, 7066, 7068, 7071, 7074, 7089, 7092-7093, 7110, 7220, 7269-7270, 7307-7308 |
| custom\_components/roommind/device\_hold\_services.py              |       38 |        0 |    100% |           |
| custom\_components/roommind/diagnostics.py                         |      239 |        3 |     99% |114, 117, 129 |
| custom\_components/roommind/fan.py                                 |       82 |       13 |     84% |77-78, 92, 109-113, 116-117, 121-122, 125 |
| custom\_components/roommind/heat\_source\_services.py              |       18 |        5 |     72% |     33-37 |
| custom\_components/roommind/humidifier.py                          |       66 |        6 |     91% |74, 79-80, 100, 103-104 |
| custom\_components/roommind/managers/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/managers/adaptive\_comfort\_manager.py |      264 |        2 |     99% |  198, 506 |
| custom\_components/roommind/managers/air\_quality\_manager.py      |      128 |        0 |    100% |           |
| custom\_components/roommind/managers/boiler\_manager.py            |      504 |       16 |     97% |359, 385, 387, 397-398, 418, 436, 472, 498-499, 518-520, 533-534, 785 |
| custom\_components/roommind/managers/cold\_room\_manager.py        |       53 |        0 |    100% |           |
| custom\_components/roommind/managers/compressor\_group\_manager.py |      360 |        8 |     98% |121, 182, 207, 266-267, 331, 339, 453 |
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
| custom\_components/roommind/managers/occupancy\_manager.py         |      224 |        6 |     97% |334-337, 355-356 |
| custom\_components/roommind/managers/pending\_shutdowns.py         |       64 |        1 |     98% |        56 |
| custom\_components/roommind/managers/power\_budget\_manager.py     |      368 |        2 |     99% |   394-395 |
| custom\_components/roommind/managers/recent\_temps.py              |       66 |        0 |    100% |           |
| custom\_components/roommind/managers/residual\_heat\_tracker.py    |      209 |        4 |     98% |138, 141, 260, 290 |
| custom\_components/roommind/managers/room\_climate.py              |      105 |        3 |     97% |137, 139, 152 |
| custom\_components/roommind/managers/start\_power\_learner.py      |       62 |        1 |     98% |       101 |
| custom\_components/roommind/managers/valve\_manager.py             |      132 |        1 |     99% |       238 |
| custom\_components/roommind/managers/weather\_manager.py           |      139 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_impact\_manager.py    |       17 |        0 |    100% |           |
| custom\_components/roommind/managers/window\_manager.py            |      188 |        3 |     98% |   275-277 |
| custom\_components/roommind/repairs.py                             |       42 |        1 |     98% |        54 |
| custom\_components/roommind/select.py                              |       83 |       14 |     83% |     27-43 |
| custom\_components/roommind/sensor.py                              |      287 |       10 |     97% |83, 338-339, 343-344, 348-349, 482, 502-503 |
| custom\_components/roommind/services/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| custom\_components/roommind/services/analytics\_service.py         |      362 |       38 |     90% |70, 74-75, 83-84, 99, 140, 180-192, 268, 273, 508, 638-639, 641-642, 644-645, 651-663, 716-724 |
| custom\_components/roommind/services/analytics\_stats.py           |      253 |        4 |     98% |94, 123, 131, 173 |
| custom\_components/roommind/services/control\_preview.py           |       56 |        2 |     96% |    24, 42 |
| custom\_components/roommind/services/heating\_cost.py              |       29 |        0 |    100% |           |
| custom\_components/roommind/services/heating\_report.py            |      133 |        2 |     98% |   254-255 |
| custom\_components/roommind/services/model\_backtest.py            |       70 |        0 |    100% |           |
| custom\_components/roommind/store.py                               |      226 |        0 |    100% |           |
| custom\_components/roommind/switch.py                              |      171 |        3 |     98% |32, 168-169 |
| custom\_components/roommind/utils/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| custom\_components/roommind/utils/area\_utils.py                   |       15 |        1 |     93% |        25 |
| custom\_components/roommind/utils/climate\_commands.py             |       47 |        0 |    100% |           |
| custom\_components/roommind/utils/comfort\_insights.py             |      160 |        0 |    100% |           |
| custom\_components/roommind/utils/dehumidifier\_forecast.py        |       25 |        0 |    100% |           |
| custom\_components/roommind/utils/device\_utils.py                 |      152 |        0 |    100% |           |
| custom\_components/roommind/utils/heat\_source\_choice.py          |       21 |        0 |    100% |           |
| custom\_components/roommind/utils/heat\_source\_strategy.py        |       82 |        1 |     99% |       155 |
| custom\_components/roommind/utils/history\_store.py                |      212 |        2 |     99% |  292, 416 |
| custom\_components/roommind/utils/humidity\_targets.py             |       38 |        0 |    100% |           |
| custom\_components/roommind/utils/mold\_utils.py                   |       76 |        4 |     95% |175-176, 179-180 |
| custom\_components/roommind/utils/night\_mode.py                   |       40 |        1 |     98% |        21 |
| custom\_components/roommind/utils/notification\_utils.py           |       85 |        2 |     98% |  162, 165 |
| custom\_components/roommind/utils/presence\_utils.py               |       51 |        0 |    100% |           |
| custom\_components/roommind/utils/privacy.py                       |       10 |        0 |    100% |           |
| custom\_components/roommind/utils/room\_insights.py                |       49 |        5 |     90% |27, 57, 59, 65, 67 |
| custom\_components/roommind/utils/schedule\_utils.py               |      161 |        0 |    100% |           |
| custom\_components/roommind/utils/sensor\_utils.py                 |       41 |        2 |     95% |    21, 36 |
| custom\_components/roommind/utils/temp\_utils.py                   |       69 |        9 |     87% |74-75, 86, 113-114, 120-123 |
| custom\_components/roommind/websocket\_api.py                      |      546 |       18 |     97% |437, 451, 979-982, 1014-1015, 1352-1357, 1516-1517, 1670-1671, 1720-1721, 1785-1786 |
| **TOTAL**                                                          | **16700** |  **632** | **96%** |           |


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