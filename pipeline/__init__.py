"""网络安全日报系统 — 数据处理管道

9 步流水线（括号内为该步骤的独立产物文件）：

  1.  fetcher             RSS/API 信源并发抓取                  -> data/raw_items.json
  2.  parser              解析为统一数据结构（时间归一到 UTC）    -> data/parsed_items.json
  3.  deduplicator        URL 规范化去重 + 标题相似度去重 + 过期过滤
                                                               -> data/deduped_items.json
  4.  keyword_filter stg1 标题+前200字快速评分，<30 分提前丢弃     -> data/parsed_items.json
  5.  fulltext_extractor  短摘要文章抓取原文（原地增强，并发+SSRF 防护）
                          + 5.5 正文指纹去重/跨周台账（Hamming≤3、72h 窗）
  6.  keyword_filter stg2 完整评分 + 分类 + 内容类型             -> data/classified_items.json
  7.  llm_processor       TextRank 抽取式摘要                    -> data/enhanced_items.json
  8.  translator          非中文内容 → 中文（腾讯云 TMT）          -> data/translated_items.json
  9.  report_generator    Jinja2 渲染单份响应式 HTML 报告         -> reports/Security_Reports.html

评分阈值（config/scoring_keywords.json 的 thresholds）：≥80 收录，50-79 待复核，<50 丢弃；
阶段1 预筛 <30 提前丢弃。阶段1 与阶段2 使用同一套评分口径，分值可直接比较。

每次运行会先清空全部中间产物，且任一步失败即中止（不生成报告、保留上一版报告）。

主要入口: app.py --run
Web 管理:  app.py server [port]
"""

from importlib import import_module

# 步骤入口按需加载：导入 pipeline 包时不再连带加载全部 9 个步骤。
# 此前一次包导入约 4.4 秒（bs4/jinja2/feedparser 全量加载），且只用到
# orchestrator 的调用方也会被某个步骤的可选依赖拖累。
_EXPORTS = {
    "atomic_write": ".utils",
    "precompress": ".utils",
    "load_secrets": ".utils",
    "fetch_all": ".steps.fetcher",
    "parse_all": ".steps.parser",
    "init_default_keywords": ".steps.keyword_filter",
    "run_stage1": ".steps.keyword_filter",
    "run_stage2": ".steps.keyword_filter",
    "extract_fulltext": ".steps.fulltext_extractor",
    "deduplicate": ".steps.deduplicator",
    "translate": ".steps.translator",
    "enhance": ".steps.llm_processor",
    "generate_report": ".steps.report_generator",
    "run_pipeline": ".orchestrator",
}

__all__ = list(_EXPORTS)


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
