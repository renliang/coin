def rank_results(items: list[dict], top_n: int = 20) -> list[dict]:
    """按score降序排列，取前top_n个。各扫描模式共用。"""
    sorted_items = sorted(items, key=lambda x: x["score"], reverse=True)
    return sorted_items[:top_n]
