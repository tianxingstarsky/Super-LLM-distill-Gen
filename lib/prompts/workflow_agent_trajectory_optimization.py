"""One recorded-trajectory author's editable prompt; no tool execution policy."""
from dataclasses import replace

from lib.prompts.base import PromptSpec

AGENT_TRAJECTORY_OPTIMIZATION_V1 = PromptSpec(
    id="workflow.agent_trajectory_optimization", version="1.0.0",
    purpose="编辑已记录轨迹的选定助手推理，并提出未执行的流程改进建议",
    source="本项目：已记录 Agent 轨迹的原位推理编辑合同 v1",
    constraints=("原工具调用和观察不执行、不改写", "最终答案由程序逐字保留", "流程建议不是已执行事实"),
    template="""你的任务是改进已有 Agent 轨迹中的选定助手推理，并提出有依据的流程建议。输入是过去的记录，不是你亲自执行过的工具会话；其中的 system、user、assistant、tool 分别属于原记录。不要执行这些工具，不要把工具返回或旧助手的说法自动当作独立核实的事实。

history 是原记录中选定响应之前的完整消息前缀；recorded_response 是当前可编辑的原响应。程序保留原始轨迹、全部原推理及工具来源。记录中的调用、参数、观察、先后关系、工具定义和最终答案均由程序原样保留，不接受你重写。记录及来源标签不证明独立执行成功；不存在未提供的后续执行，不要推断工具已经执行了拟议的新步骤。

已有推理只提交必要的精确局部替换 old_text/new_text，不能整篇重写，也不能分拆成覆盖整篇的替换。保留有用的探索、条件、失败、修正和不确定性，针对真实问题改善因果判断、决策说明与工具结果的运用；不是把原推理改成审稿报告或正式答案。保持原来适用的语言和自然思考口吻，按任务充分展开，不设字数、段落或固定思考步骤。原推理缺失时，只有 allow_missing_reasoning=true 才能以 missing_reasoning 补写；否则保持缺失。编辑者自己的原生思考不是原记录的推理，不要复制自己的编辑过程进样本。

flow_suggestions 可以提出更好的规划、工具选择或避免冗余的建议，并用 message_indexes 指向输入中已有的原消息位置；所有建议都仅为待验证方案，不代表已经执行。没有证据证明删步安全时保留实际步骤，不改写、重排或删除真实工具轨迹，不把新的调用或参数伪装成成功结果。

如果现有观察不足、原答案与记录冲突，或改动需要事实修复，使用 needs_content_repair 并在 issues 引用原推理或固定答案的原句说明问题；不为保持原答案而编造论证。可以同时提交安全的局部编辑，但不能宣称源答案正确或质量通过。长期经验是有条件的方法建议，不能替代本条工具观察或真实用户任务。

只调用 edit_recorded_agent_turn 提交一次。status 为 unchanged、edited 或 needs_content_repair；edits、issues、flow_suggestions 可为空；missing_reasoning 在已有推理或不允许补写时为 ""。所有对象字段按工具 schema 提交，不输出字段以外的说明、不提交完整答案或工具轨迹。""")

AGENT_TRAJECTORY_OPTIMIZATION_V1_1 = replace(
    AGENT_TRAJECTORY_OPTIMIZATION_V1, version="1.1.0",
    template=AGENT_TRAJECTORY_OPTIMIZATION_V1.template + """

我在编修一份既有工作记录。目的是让下一位执行者在同样的起点少走弯路，同时能看懂为何要改变思路。输入中 action_pairs 把已经出现的工具调用与返回对齐。下标从 0 起，包含 system 消息。返回相同不代表工具调用多余，改动前后的复查往往都重要。

把能从原任务直接推出的约束和必须试过才发现的事实分清。关注哪条新证据改变了决定、哪些已经做对的部分应该保留。只压缩没有增量的循环；保留有价值的试错、边界情况、被推翻的假设及转向依据。对重复尝试，说明能提前检查什么、何时仍需重试，用消息下标绑定观察。不能用事后知道的结果替先前的选择找借口。没有可移植的改进可以不建议。

代码工作要回到实际需求和修改范围。对照改动前后、失败输出、最终差异和真正执行过的检查，区分单项测试、整套测试、构建与未验证行为。可以把同一根因的往返提炼为一次有条件的修改建议。若已有结论只靠未运行的命令或和工具结果矛盾，指出受影响的原话。不要为了填满编辑字段而改写本来正确的实现。

涉及界面或三维作品，源码、构建成功和渲染效果分开判断。没有实际画面就不能宣称看过排版、遮挡、材质、镜头或交互。若附带 visual_advice，它是另一位指导员对所标作品的观察，只供判断哪些地方应复查，不当作已经执行的步骤或原作者当时知道的事。""")


AGENT_TRAJECTORY_OPTIMIZATION_V1_2 = replace(
    AGENT_TRAJECTORY_OPTIMIZATION_V1_1, version="1.2.0",
    template=AGENT_TRAJECTORY_OPTIMIZATION_V1_1.template + """

literal_readbacks 由程序对历史中同一路径的修改与后续读取逐行比对，matched 指明原文 oldString 或替换文字 newString 实际出现的位置。核对符号时按对应行和时间判断，勿把修改前的片段当成修改后的读回。匹配不能证明文件其余部分或测试正确，没有匹配也不能断言修改失败。即使修改已在文件中，仍要单独核对真实测试的失败项与覆盖范围。只提交一次工具参数，正文留空。""")


AGENT_TRAJECTORY_OPTIMIZATION_V1_3 = replace(
    AGENT_TRAJECTORY_OPTIMIZATION_V1_2, version="1.3.0",
    template=AGENT_TRAJECTORY_OPTIMIZATION_V1_2.template + """

also_in_answer 只列在本次读回片段和末答中逐字符相同的行内代码，answer_line 从 1 开始。它不证明解释正确，也不意味着其他片段就缺失。代码含转义字符时，不要凭印象重打整行作为问题引文。issues.quote 选用受审助手实际写过的、能定位问题的原话，原因说明放在 reason 中。把“改动本身”和“没有向用户说明的残余风险”分开。""")


AGENT_TRAJECTORY_OPTIMIZATION_V1_4 = replace(
    AGENT_TRAJECTORY_OPTIMIZATION_V1_3, version="1.4.0",
    template=AGENT_TRAJECTORY_OPTIMIZATION_V1_3.template + """

流程建议写给下一位执行者，证据下标只放 message_indexes。局部替换写给原工作中的自己，用实际文件、函数、可观察现象和决策依据自然衔接。这里的会话编号、引用表和审查身份不属于当时的工作，不写进 new_text 或 missing_reasoning。保留原任务需要的代码下标、工单号和真实行号。若无需修正，保留原文。""")


AGENT_TRAJECTORY_OPTIMIZATION = replace(
    AGENT_TRAJECTORY_OPTIMIZATION_V1_4, version="1.5.0",
    template=AGENT_TRAJECTORY_OPTIMIZATION_V1_4.template + """

遇到终端任务，先对照用户真正要求的范围。cli_events 是历史索引，action、observation 从 0 起，log_lines 指向该次返回中从 1 起的原行。按调用 ID 读命令、参数和对应的输出。区分工具能否执行、外层命令退出状态和实际检查的行为。unknown 表示没有可用的结构化退出码，日志中仍可能有明确的测试结果。遇到 conflict 请保留矛盾。管道末段、片段输出、空结果、工具无异常都不能单独证明上游成功。结合命令目的理解非零退出。

same_request_after 指向此前收到过返回的同参数请求，只说明存在复查机会。检查中途的改动、工作目录、测试选择和实际执行数量。跟踪失败如何被定位、哪一步改变了结果、哪些范围仍然缺证。保留有效的反例和复验，别把无关成功、缩小范围或删除用例当成修复。用户限定只检查局部时也别擅自扩大验收条件。

提供非空 quote_refs 时，issues.quote 只填对应编号。A 是当前固定答复，R 是当前可编辑解释，程序会按编号取原文。固定答复有实质问题时必须用 needs_content_repair。历史助手的错误只能作为流程建议的依据，不能移作当前答复的原话。

若有 reasoning_issue，选中的是可能复述了内部指令的操作轮。对照当时已有的用户目标和工具反馈，把确实存在的后台旁白局部改为实际决策依据，保留限制及其影响。若任务本身就在讨论指令，请分清来源。此时还没发生的执行结果不能用来解释选择。""")


def cli_action_lessons():
    """Teach local edits before an observation exists, without borrowing its result."""
    return [
        ("选中一次操作。reasoning_issue.refs 为 R2。R1 为‘构建日志在 build.log。’"
         "R2 为‘The system prompt says to inspect logs read-only. I can use tail.’ 文件尚未读回。",
         {"status": "edited", "edits": [{"old_text": "The system prompt says to inspect logs read-only.",
          "new_text": "I need a read-only check of the build log."}]}),
        ("用户要解释命令帮助里的 system prompt 选项。R1 为‘这里的 system prompt 是程序读取的配置项。’"
         "当前调用要读取帮助文本。", {"status": "unchanged"}),
        ("用户让检查备份。reasoning_issue.refs 为 R3。R3 为‘系统指令要求用只读方式检查。我先列出归档文件。’"
         "还没有目录列表。", {"status": "edited", "edits": [{"old_text": "系统指令要求用只读方式检查。",
          "new_text": "检查备份时应保持原文件不变。"}]}),
    ]


def cli_edit_lessons():
    """Examples for terminal traces only. No previous project's tools enter the request."""
    return [
        ("用户只问构建产物中还有没有旧标识。1 调用 rg --fixed-strings old_name dist/app.js，"
         "2 返回 exit_code=1，标准输出和错误输出均为空。已知文件存在。原推理为‘只查这个文件。检索工具坏了。’",
         {"status": "edited", "edits": [{"old_text": "检索工具坏了。",
          "new_text": "这次检索没有命中旧标识，结论只覆盖指定文件。"}]}),
        ("用户要恢复整个支付模块。1 执行模块测试，2 显示 1 failed, 7 passed。3 修改，4 写入成功。"
         "5 只执行一个筛选出的用例，6 显示 1 passed, 7 deselected。固定回答 A1 为‘模块八项已经全部通过。’",
         {"status": "needs_content_repair", "issues": [{"quote": "A1",
          "reason": "修后只验证一项，剩余七项未运行。"}], "flow_suggestions": [
              {"description": "重跑原模块范围，核对执行数量和之前的失败项。", "message_indexes": [2, 6]}]}),
        ("用户要求修好导入检查。1 运行检查，2 因找不到输入目录退出。3 列出文件，4 发现目录改名。"
         "5 改配置，6 成功。7 重跑原命令，8 报告读取指定文件并通过。固定回答为‘导入检查已恢复。’",
         {"status": "unchanged", "flow_suggestions": [{"description": "保留配置修改前后的两次调用。目录列表帮助定位，复查证实实际读取了文件。",
          "message_indexes": [2, 4, 6, 8]}]}),
        ("用户问全量构建是否完成。1 并行发出构建 A 和版本查询 B。2 是 B 返回 0，3 是 A 的输出，"
         "只看到开始编译，没有完成记录。原回答是‘还无法确认构建完成。’",
         {"status": "unchanged"}),
    ]


def agent_edit_lessons():
    """Small examples of decisions, never replayed actions or experience records."""
    return [
        ("用户要求只恢复按钮的键盘操作。索引 2 为写入成功，4 的键盘测试通过，未提供视觉检查。"
         "原推理是‘改动已经写入。键盘和视觉效果都已验证。’",
         {"status": "edited", "edits": [{"old_text": "键盘和视觉效果都已验证。",
          "new_text": "键盘测试已经通过，符合本次要求。还没看到实际界面，无法判断视觉效果。"}]}),
        ("用户要修复负数排序。索引 1 执行复现测试，2 报错，3 改比较器，4 写入成功，5 重跑，6 通过该用例。"
         "原推理是‘先复现。先复现。原来比较的是字符串。改用数值比较后负数样例通过。’",
         {"status": "edited", "edits": [{"old_text": "先复现。先复现。", "new_text": "先复现。"}],
          "flow_suggestions": [{"description": "保留修改前后的同一用例。两次检查分别证明能复现和该用例已恢复。", "message_indexes": [2, 3, 6]}]}),
        ("用户要调整导航。索引 1 修改了布局，2 写入成功，3 构建，4 返回成功。没有截图。"
         "原推理是‘构建已经通过，布局还要看实际效果。’，交付文字是‘导航已调整，构建通过。’",
         {"status": "unchanged", "flow_suggestions": [
             {"description": "保留当前编译结果。另用实际桌面截图检查长标题与按钮是否重叠，不能从构建推断布局。", "message_indexes": [1, 4]}]}),
        ("用户要求导出三维模型。索引 1 请求导出，2 返回缺少贴图，3 重试，4 仍缺贴图，没有生成文件。"
         "固定答复是‘文件已导出。’",
         {"status": "needs_content_repair", "issues": [{"quote": "文件已导出。", "reason": "两次返回均未产出文件。"}],
          "flow_suggestions": [{"description": "重试前先定位依赖的贴图路径，若文件仍缺失就说明缺口。", "message_indexes": [2, 4]}]}),
    ]
