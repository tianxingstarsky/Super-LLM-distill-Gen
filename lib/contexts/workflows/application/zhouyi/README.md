# 周易研读与旧任务回放

[study_records](../zhouyi_study.py) 按底本顺序编排 69 条全文背诵、384 条经象对读、384 条爻变和 64 条卦象比较。默认使用固定种子 0，无须模型。传入 `ask` 时，只让该函数拟写背诵的追问，保留首篇卷首要求和所有照录答案。

- [recitation.py](recitation.py) 处理逐章背诵和可选追问。依次连接每条背诵的末答应得到完整底本。
- [reading.py](reading.py) 组织经象对读、上下卦对应爻和相邻爻追问。
- [structure.py](structure.py) 根据[领域层](../../domain/zhouyi/README.md)计算的变卦和差异爻位组织问题与核对步骤。
- [records.py](records.py) 统一研读消息格式、记录标识和原文位置。

[zhouyi_branch.py](../zhouyi_branch.py) 和 [legacy.py](legacy.py) 供旧版分支回放，保留当时的取样次序、请求文本和首轮排版。新占例由 [consultations.py](consultations.py) 取得虚构访客与可选卦爻。指导员自主选行，回答与评审走标准 SFT。
