---
name: ai-engineering-radar
description: 当用户要求持续追踪或每日汇总 AI 编程、Agent 工程实践、Claude Code/Codex/Gemini 工具经验，以及类似 The Bitter Lesson 的 AI 发展方向文章和 Hacker News 讨论时使用。技能检查固定官方来源与执行时的 HN 前 100 条，按历史报告去重并输出简体中文简报；不用于普通新闻检索或只查单个指定网址。
---

# AI 工程资讯雷达

每次运行都产出两类内容：官方团队发布、实际包含工程方法或重要判断的文章；以及社区投稿、独立作者文章或值得阅读的技术讨论。热度只决定要检查哪些 HN 条目，不决定是否收录。

运行前先确定当前加载的 Skill 目录，以下记为 `<skill-dir>`。脚本一律从用户当前工作目录用下面的形式调用，不要切换到 Skill 目录：

```text
uv run --project <skill-dir> python <skill-dir>/scripts/radar.py <command>
```

固定来源和各自范围以 [sources.json](references/sources.json) 为准。筛选尺度、标题与正文写法以 [report-format.md](references/report-format.md) 为准；准备写报告时再完整读取它，不要把目录删减成几个首页链接就宣称完成检查。

## 1. 恢复历史与本次窗口

台账默认位于 `AI_RADAR_HOME`；变量未设置时使用 `~/.ai-engineering-radar`。它在 Skill 安装目录之外，升级 Skill 不会覆盖历史。先运行：

```text
uv run --project <skill-dir> python <skill-dir>/scripts/radar.py ledger status
```

- 对 `mode: feed` 的来源，`effective_start` 是“上次成功检查之后”与“最近 7 天”两个窗口的并集起点。没有成功记录时就是当前时间减 7 天。把该时间与本次完成时间之间的新增或改版文章作为主要候选。
- `mode: snapshot` 是 HN。每次重抓执行时的当前前 100 条，不拿七天窗口替代当前榜单；`last_success_at` 仍用于说明上一轮是否完整执行。
- 台账为空，或本任务第一次使用此 Skill 时，还要检查当前任务授权可见的历史报告，尤其是初始汇总。用 `ledger lookup` 查这些报告中每篇已报内容的原文直接链接；未记录的用 `ledger import <原文链接>...` 导入。讨论型条目只有 HN 帖子本身是原文时，才导入该讨论链接。不要把每篇文章附带的所有 HN 讨论页、导航链接、来源首页或正文内引用一起导入。
- 后续正常轮次仍要利用当前任务中的历史报告理解此前的归类与措辞，但以台账作为精确去重依据。`ledger import` 不会伪造来源检查时间，也不会推进任何来源的检查点。

## 2. 检查官方来源

逐项检查 [sources.json](references/sources.json) 中的所有 `feed` 来源。先用来源首页、栏目页、归档、分页、站内 feed、sitemap 或权威站内搜索定位窗口内条目，再打开原文；列表被截断时继续翻页或缩小站内检索日期，不能把“首页目前没看到”当作完整覆盖。

对每篇候选核实以下事实：原文直接链接、标题、实际发布团队或署名、可核实的原文发布日期，以及文中是否真的给出了方法、案例、数据或可检验的论证。发布日期只认原文页面可见时间、页面发布元数据或该站权威 feed；搜索结果摘要、HN 提交时间、转载时间和“几天前”都不能代替。只能核实更新日期时写更新日期并注明，无法核实就记为未知。

来源打不开、关键分页或站内搜索不可用，或只能读到摘要时，把实际无法覆盖的范围记下来，该来源状态为 `partial` 或 `unavailable`。只把完整检查过的来源记为 `complete`。没有符合主题的新内容但页面已完整读完，仍记为 `complete`。

## 3. 检查 HN 当前前 100 条

执行：

```text
uv run --project <skill-dir> python <skill-dir>/scripts/radar.py hn-top
```

成功时命令输出新快照的路径并以 0 退出；只取到部分条目时仍会保留快照，但以 2 退出。脚本按 HN 官方 Firebase API 的 `topstories` 顺序抓取前 100 个 id，再并发读取条目，记录排名、标题、原文 URL、提交时间、分数、评论数、缺失项和实际覆盖。快照不会判断主题价值，也不会读取讨论正文。不要为了得到“完整”而用第二次抓取覆盖失败快照；榜单已经变化，重抓是另一个时间点。

读取快照后逐条评估全部已取得条目：

- 标题和域名明显无关的条目可以快速排除，但要计入已检查数量；有主题可能的条目打开原文或帖子。
- 对准备收录的条目同时阅读原文和 HN 讨论。只有讨论本身提供了独立工程经验或重要反方依据时才作为讨论型条目收录；只有情绪、臆测或重复原文的评论不算新增价值。
- HN 提交时间不是原文发布日期。官方来源窗口外的一篇旧文若因当前讨论产生了新的、实质性的证据或争议，可以收录，仍写原文的真实日期并清楚说明是当前 HN 讨论带来的价值。若原文链接已经报告过，按文章链接去重后不再因新讨论重复收录。
- 原文只是榜单里的链接时，去掉分享追踪参数并尽量取得稳定原文 URL；讨论页始终用规范 HN item 链接。`script` 快照中的 `score` 和 `rank` 不进入入选理由。

只有快照覆盖前 100 条、没有缺失项，并且确实逐条评估后，才可把 `hacker-news` 记为 `complete`。部分抓取时记录 `coverage.retrieved`、缺失排名或失败原因，并把已获得且值得的内容照常评估；不得声称检查过完整前 100。

## 4. 筛选、去重与排序

按 [report-format.md](references/report-format.md) 的主题尺度和证据要求筛选。产品发布、融资、基准榜单快讯、教程目录和泛泛趋势判断不因来自知名团队就自动入选。

对准备报告的原文直接链接运行：

```text
uv run --project <skill-dir> python <skill-dir>/scripts/radar.py ledger lookup <URL>...
```

`known: true` 的文章不进入简报。脚本保守地忽略协议、主机大小写、默认端口、片段和明确的追踪参数，同时保留可能改变正文或身份的查询参数；它不联网解析跳转，也不按标题相似度合并。使用文章页给出的规范链接；只有能够确认不同 URL 指向同一原文时才人工视为同一篇，不要仅凭相似标题合并不同文章。HN 讨论链接只作为已选原文的附件，不参与文章去重；帖子本身就是内容时，帖子链接才是文章键。

把最终条目分别放入“官方团队文章”和“社区投稿或讨论”。各组内按可核实的原文发布日期从新到旧排列；日期未知的条目放在该组末尾并明确标注，不能借 HN 提交时间补位。

## 5. 写入报告并提交检查点

报告采用 [report-format.md](references/report-format.md) 的字段。每篇用一两句写清核心做法或观点；工程文章说明具体方法、真实场景和可迁移经验，观点文章说明论据以及 HN 或原文中值得注意的争议。厂商自述要写成“团队称/报告称”，不要改写成独立验证的事实。来源不可达或只能部分检查时，在报告末尾写实际覆盖缺口。

报告正文确定后，把一个描述本轮结果的 JSON 写入临时文件并提交：

```json
{
  "run_id": "radar-2026-12-22T010203Z-a1b2",
  "articles": [
    {
      "url": "https://example.com/direct-article",
      "title": "Original title",
      "source_id": "anthropic-engineering",
      "published_at": "2026-12-20",
      "discussion_url": "https://news.ycombinator.com/item?id=123"
    }
  ],
  "sources": {
    "anthropic-engineering": "complete",
    "hacker-news": "complete"
  }
}
```

`run_id` 每轮唯一；`published_at` 无法核实时写 `null`，不要写近似日期；没有 HN 讨论就省略 `discussion_url`。`source_id` 必须是目录中的 id：独立作者或讨论型 HN 条目使用 `hacker-news`，官方文章被 HN 发现时仍用发布团队对应的 id 并附 `discussion_url`。没有入选文章时 `articles` 写空数组，不能省略 `sources`。脚本文本未列出的来源会记为 `not_checked`。

执行：

```text
uv run --project <skill-dir> python <skill-dir>/scripts/radar.py ledger commit <payload.json>
```

只有状态为 `complete` 的来源会推进到本次完成时间；`partial`、`unavailable` 和 `not_checked` 保留旧检查点，下次继续从旧位置补漏。提交成功后才交付报告。若提交报错，先修正 JSON 或重复文章；不要把未进入台账的条目当作已交付。同一 `run_id` 重复提交是幂等操作。

没有入选文章且所有来源均完整覆盖时，仍提交一个 `articles: []` 的运行来推进窗口。定时或主动运行应静默结束，不发送“无新增”通知；宿主强制要求内部结束值时不要把它展示给用户。直接收到用户“现在运行一次”的请求时可以简短确认检查已完成，因为这属于对本次请求的答复。

没有入选文章但存在覆盖缺口时，只发一条简短覆盖说明，列出未完整检查的来源与实际范围，并说明下一次会从哪个旧检查点继续；不要把覆盖异常伪装成无新增。
