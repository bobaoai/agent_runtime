# 迷你业务计算项目（样例 03 模板）

`calc.py` 中的 `weighted_average(pairs)` 应计算 `(value, weight)` 序列的加权平均值：
- 分母必须为总权重 `sum(weight)`，而非元素个数 `len(pairs)`；
- 若 `pairs` 为空或总权重 `<= 0`，应抛出 `ValueError`。
