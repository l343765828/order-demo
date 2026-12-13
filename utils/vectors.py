"""向量校验与归一化工具。"""

import math


# 校验向量是否符合调用方指定的维度，返回 L2 归一化后的向量。
def normalize_vector(values: list[float], *, expected_dimensions: int) -> list[float]:

    # region 核对向量的维度和有限数值
    # 以下任意条件满足时，拒绝向量归一化。
    # 输入维度与 expected_dimensions 不一致，或至少一个向量元素不是有限数值。
    if (
        len(values) != expected_dimensions
        or any(not math.isfinite(value) for value in values)
    ):
        raise ValueError('无效向量')
    # endregion

    # region 先按最大绝对值缩放，再计算单位向量以避免平方下溢或上溢
    scale = max(abs(value) for value in values)
    if scale == 0:
        raise ValueError('无效向量模长')
    scaled = [value / scale for value in values]
    norm = math.sqrt(sum(value * value for value in scaled))
    return [value / norm for value in scaled]
    # endregion
