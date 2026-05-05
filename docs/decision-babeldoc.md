# BabelDOC 验证与方向决策

**日期**：2026-05-05
**验证样本**：`ANSI_AAMI EC57_2012 2.pdf`（心律/ST 段测量算法性能测试标准，46 页）
**翻译范围**：第 1-3 页
**模型**：`gpt-5.4`（Draeger Gaia 网关，OpenAI 兼容端点）
**BabelDOC 版本**：0.5.24

---

## 结论（TL;DR）

**决策**：**采用"包装 BabelDOC"路径**（符合 Phase A 决策阈值）。
**工作量预期**：Phase B 第一个里程碑（M1 Python 后端骨架 + CLI）~3-5 天可达成。

---

## R1 风险 spike 结果（源码阅读）

> 原计划中最关键的风险：BabelDOC 是否支持自定义 Provider，注入点在哪？

**答案**：风险大幅降低。BabelDOC 有**明确的 provider 抽象**。

### 关键位置

- [.venv-babeldoc/Lib/site-packages/babeldoc/translator/translator.py](../.venv-babeldoc/Lib/site-packages/babeldoc/translator/translator.py) — 翻译器 ABC 与 OpenAI 实现
  - `BaseTranslator` (第 79 行) — ABC，需实现 `do_translate` 和 `do_llm_translate`
  - `OpenAITranslator` (第 203 行) — 内置唯一 provider
- [babeldoc/glossary.py](../.venv-babeldoc/Lib/site-packages/babeldoc/glossary.py) — 术语表完整实现（CSV 导入 + Intel Hyperscan 高速匹配）
- [babeldoc/main.py](../.venv-babeldoc/Lib/site-packages/babeldoc/main.py) — CLI 入口，支持 `--custom-system-prompt`、`--glossary-files`、`--auto-extract-glossary`

### 意外红利

| 能力 | BabelDOC 已内置 | 对 Phase C 的影响 |
|------|-----------------|-------------------|
| Provider ABC (`BaseTranslator`) | ✅ | 加 Anthropic 翻译器 ~150 行即可 |
| OpenAI 兼容端点 (`--openai-base-url`) | ✅ | Claude 接入的捷径（先用 OpenAI 兼容代理） |
| 术语表（CSV + Hyperscan） | ✅ | **Phase C 术语表可直接复用** |
| LLM 自动术语抽取 | ✅ (`--auto-extract-glossary`) | 意外功能，可直接暴露给用户 |
| 自定义 system prompt | ✅ (`--custom-system-prompt`) | Phase C prompt caching 的 Layer 1 可以直接注入 |
| OpenAI automatic cache 追踪 | ✅ (`cached_tokens`) | 缓存命中率统计免费获得 |

### 需要新增的能力

| 能力 | 工作量 | 说明 |
|------|--------|------|
| Anthropic / Claude provider | ~150 行 | 继承 `BaseTranslator`，实现 `do_translate` + `do_llm_translate`，处理 `cache_control` 块 |
| Provider 注册表与 CLI 开关 | ~100 行 | BabelDOC main.py 写死 `--openai` 分支，需加 `--anthropic` |
| Anthropic prompt caching 分层 | ~200 行 | 4 层 cache_control 断点策略 |
| 适配推理模型参数差异 | ~50 行 | 见下文 R1b |

**总计新增代码约 500 行**，对比从零实现 PDF 翻译（保守估计 5000+ 行）划算得多。

---

## R1b 新发现：推理模型参数兼容性

**问题**：`gpt-5.4` 是新一代推理模型，不接受：
- `max_tokens` — 必须用 `max_completion_tokens`
- `temperature` — 根本不支持
- `reasoning_effort` 是**顶层参数**，不是 `extra_body.reasoning.effort`（BabelDOC 写错了）

**BabelDOC 原硬编码问题**：
1. [translator.py:318](../.venv-babeldoc/Lib/site-packages/babeldoc/translator/translator.py#L318) 写死 `max_tokens=2048`
2. [translator.py:247-248](../.venv-babeldoc/Lib/site-packages/babeldoc/translator/translator.py#L247) 把 `reasoning` 放进 `extra_body`，实际 API 要求顶层

**首次运行结果**（未打补丁）：38/38 翻译调用全部失败，BabelDOC 回退成原文输出：
```
Translation completed. Total: 38, Successful: 0, Fallback: 38
Total tokens: 0
```

**临时修复**（已在 venv 内 patch，**不提交**）：
- `max_tokens=2048` → `max_completion_tokens=2048`
- 移除 `extra_body["reasoning"]`，改为 `options["reasoning_effort"] = self.reasoning`（顶层）
- CLI 加 `--no-send-temperature`

**Phase B 正式修复方案**：
1. 我们自己的 Python 后端层继承 `OpenAITranslator`，覆盖 `do_translate` / `do_llm_translate`，按模型前缀（`o1-*`, `o3-*`, `gpt-5*`）自动适配参数
2. 向 BabelDOC 上游提 PR

---

## A/B 测试：reasoning_effort=high 的增益

同样 1-3 页、同样模型 gpt-5.4，对比无 reasoning 和 `reasoning_effort=high`：

| 维度 | 无 reasoning | reasoning=high |
|------|------|------|
| Prompt tokens | 7513 | 7513 |
| Completion tokens | 2404 | **11910**（含 reasoning tokens） |
| Total tokens | 9917 | **19423 (2.0x)** |
| 术语一致性（"Draeger"全文） | ❌ 页 1 "德尔格" / 页 3 "Draeger" | ✅ **全部"德尔格"** |
| 封面文本框合并 | ❌ "American / 国家的 / 标准" | ✅ "American / 国家 / 标准"（去掉错误的"的"） |
| 翻译流畅度 | 专业 | 略更自然 |

**结论**：
- reasoning=high 把术语一致性问题打分从 2/5 提升到 4/5（Phase A 打分表扣分最严重的一项）
- 代价是 2x 成本
- **更好的组合**：reasoning=high + 术语表（Phase C 的 `--glossary-files`）。把"Draeger"在术语表里标为"保留原文"，就既不一致也不用靠推理模型靠猜
- **Phase B 默认值建议**：`reasoning_effort=medium`（平衡点，后续给用户切换开关）

---

## 翻译质量评估

### 样本输出（页 3 - 标题页）

**原文**：
> American National Standard ANSI/AAMI EC57:2012 (Revision of ANSI/AAMI EC57:1998/(R)2008) Testing and reporting performance results of cardiac rhythm and ST segment measurement algorithms
> Abstract: This recommended practice establishes a method for testing and reporting the performance of algorithms used to detect cardiac rhythm disturbances, including the ST segment.
> Keywords: arrhythmia database, arrhythmia monitoring, ST segments, heart rate variability

**译文**：
> 美国国家标准 ANSI/AAMI EC57:2012（修订自 ANSI/AAMI EC57:1998/(R)2008）心律和 ST 段测量算法性能结果的测试与报告
> 摘要：本推荐做法规定了一种用于测试和报告检测心律失常（包括 ST 段）的算法性能的方法。
> 关键词：心律失常数据库、心律失常监测、ST 段、心率变异性

### 打分表

| 维度 | 权重 | 分数 | 说明 |
|------|------|------|------|
| 公式保留度 | 高 | N/A | 本样本无 LaTeX，需 arXiv 论文样本补充验证 |
| 排版质量 | 高 | **4/5** | 标题、条款编号、数字、日期均保留；扣分项：分散文本框合并失败（见下） |
| Claude 接入成本 | 高 | **4/5** | 无原生支持但结构清晰，~150 行可接入；OpenAI 路径经 1 行 patch 即通 |
| 翻译准确度 | 中 | **4/5** | 医疗术语专业（心律失常、心率变异性、推荐做法等） |
| 术语一致性 | 中 | **2/5** | 单文档内 "Draeger" 在页 1 译"德尔格"、页 3 保留原文——**术语表必做** |
| 单页成本 | 中 | **5/5** | 3 页 9917 tokens → ~3300 tokens/页，成本极低 |
| 速度 | 低 | **5/5** | 43s/3 页 ≈ 14s/页 |

**加权均分**（公式+排版+Claude 接入）：4.0 ≥ 阈值 3.5 → **包装路径**

### 发现的 3 个产品问题（指导 Phase B/C）

1. **文本框分散造成半翻译**：封面 "American / National / Standard" 三行分属不同 PDF 文本框，BabelDOC 的段落合并未把它们合成一段，于是分别翻译得到 "American / 国家的 / 标准"
   - **修复方向**：Phase B 调整 `--split-short-lines` 或继承 BabelDOC 的段落合并逻辑
2. **术语不一致**："Draeger" 在同一文档不同页翻译结果不同
   - **修复方向**：Phase C 的术语表（直接用 BabelDOC 的 `Glossary` + `--glossary-files`）即可解决，这印证了术语表的必要性
3. **水印**：BabelDOC 默认在页脚插入"本文档由 funstory.ai 的开源 PDF 翻译库 BabelDOC 翻译..."
   - **修复方向**：CLI 加 `--watermark-output-mode=no_watermark`（已存在）

---

## 验证成本（Phase A 实际开销）

- **样本**：3 页
- **Token 消耗**：9917 total（prompt 7513 + completion 2404）
- **墙钟时间**：43.3 秒（QPS=2）
- **峰值内存**：1.98 GB
- **全文预估**（46 页）：~152,000 tokens，不到 2.5 分钟（QPS 调高后），成本据 gpt-5.4 价格估算 **< $1**

---

## Phase B 立即要做的 5 件事（按优先级）

1. **新建 Python 后端包**（`packages/backend/`），使用 uv 管理，基于 BabelDOC 构建
2. **写 `OpenAIReasoningTranslator`** 继承 `OpenAITranslator`，按模型名切换 `max_tokens`/`max_completion_tokens` 与 `temperature` 行为
3. **写 `AnthropicTranslator`** 继承 `BaseTranslator`，支持 Anthropic SDK + prompt caching `cache_control` 块
4. **写 CLI 包装**（`python -m pdfepub_backend translate ...`），调用 BabelDOC 的 `TranslationConfig` 而不是命令行，便于集成进 Tauri sidecar
5. **Provider 注册表**（`ProviderRegistry`），把上面两个新 provider 注册进去

**当前不做的**（避免范围蔓延）：
- 公式保留度验证（需 arXiv 样本，对医疗标准文档不是阻塞项）
- 术语表 UI（M3）
- Tauri 外壳（M2）
- Prompt Caching 成本面板（M4）

---

## 附录：复现命令

环境：Windows + Git Bash + Python 3.11 venv（`.venv-babeldoc`）

```bash
# 首次预热（下载 ~120MB 模型与字体）
c:/project/pdfepub/.venv-babeldoc/Scripts/babeldoc.exe --warmup

# 翻译 3 页样本
c:/project/pdfepub/.venv-babeldoc/Scripts/babeldoc.exe \
  --files "ANSI_AAMI EC57_2012 2.pdf" \
  --openai \
  --openai-base-url "https://api.gaia.draeger.net/api/providers/openai" \
  --openai-api-key "$GAIA_PAT" \
  --openai-model "gpt-5.4" \
  --lang-in en --lang-out zh \
  --pages "1-3" \
  --output "out" \
  --no-auto-extract-glossary \
  --no-send-temperature \
  --qps 2
```

**前置条件**：
- `GAIA_PAT` 环境变量包含 Draeger Gaia 的 Personal Access Token
- `babeldoc/translator/translator.py` 已打 Phase A 临时 patch：
  - `max_tokens=2048` → `max_completion_tokens=2048`
  - 移除 `self.extra_body["reasoning"] = {"effort": ...}`
  - 在 `do_translate` 和 `do_llm_translate` 里加 `if self.reasoning: options["reasoning_effort"] = self.reasoning`

**含 reasoning=high 的完整命令**：
```bash
c:/project/pdfepub/.venv-babeldoc/Scripts/babeldoc.exe \
  --files "ANSI_AAMI EC57_2012 2.pdf" \
  --openai \
  --openai-base-url "https://api.gaia.draeger.net/api/providers/openai" \
  --openai-api-key "$GAIA_PAT" \
  --openai-model "gpt-5.4" \
  --openai-reasoning "high" \
  --lang-in en --lang-out zh \
  --pages "1-3" \
  --output "out" \
  --no-auto-extract-glossary \
  --no-send-temperature \
  --qps 2
```

**输出**：
- `out/ANSI_AAMI EC57_2012 2.zh.mono.pdf` — 纯中文版
- `out/ANSI_AAMI EC57_2012 2.zh.dual.pdf` — 英中双语对照版
