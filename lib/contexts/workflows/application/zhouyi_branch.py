"""A multi-turn example branch for the received Zhouyi, using fictional consultations."""
from datetime import datetime, timedelta
from random import Random

from lib.contexts.workflows.domain.zhouyi import parse_zhouyi


# Seeds for conversation, not canned questions. Subsequent turns supply actual constraints.
_SCENES = """
跟同学办的播客要停更，手里还有三期没发|小店门口修路，想换招牌的位置|参加城市合唱团，担心拖累声部|老同学聚会想邀请一位多年没联系的人
准备领养一只怕生的猫，家里已经有狗|接手社区读书会，有人提议改成线上|跨城调岗，伴侣暂时没法搬家|想把祖母的菜谱做成小册子，亲戚对署名有分歧
新同事总在会上打断我|民乐社两个独奏都想压轴|给朋友做了摄影集，要不要公开作品|租来的工作室太吵影响录音
志愿活动缺人，搭档临时说不来了|两条徒步路线同行人意见不一|晚上学木工还是周末练书法|毕业展想用旧衣服做装置，老师觉得难维护
搬家后如何跟邻居相处|旧友借走的相机一直没还|小组赛前要不要更换队长|社区花园浇水轮班没人接
约好的旅行突然有人想多带朋友|家庭群里两代人为了过节地点争执|独立游戏延期后怎么跟玩家说|团队里的新项目该先做原型还是写方案
原本想考级的孩子不愿练琴了|想让老爸教我修自行车但总吵起来|宠物寄养的朋友突然有事|给老街做口述史，采访对象不想露脸
书店策展主题太多难取舍|毕业后回家乡还是留在大城市找机会|同事把我的建议当自己的说了|新合租室友作息完全不同
第一次见对象的朋友，不知道带什么|出差和好友的婚礼撞期|错过外婆生日想补过|邻居提议共用阳台种花
在网上连载漫画后突然收到很多批评|准备开源一个还不完善的小工具|收到两个乐队的排练邀请|校友会聚餐报名太少
手工摊第一次出摊要选什么主题|接手濒临解散的摄影社|打算转专业但怕只是一时冲动|朋友间合办的展览要不要取消开幕式
退役的老电脑想捐给社区|家人想把老物件清理掉|选宿舍床位起了分歧|朋友婚礼上临时要我致辞
两人一起写长篇小说卡在结尾|想跟远方的姐姐恢复联系|师傅希望我留在店里当徒弟|院子里有人总堆放纸箱
参加越野接力队友时间凑不齐|想当志愿讲解员但怕临场忘词|博物馆研学安排得太满|报了陶艺课却一直没去
在合唱比赛选新曲还是老曲|朋友生气后在群里退群|公司团建想改成公益活动|社团海报两版都有人支持
给爸妈安排第一次坐飞机的旅行|和发小约好一起复习却经常迟到|剧场排练缺一名替补|做视频时搭档想追热点
组织邻里旧书交换活动|应不应该报名当研究小组负责人|大扫除翻到以前的信，该怎么处理|回母校分享经历担心太说教
换到新部门要不要主动接一个难项目|想搬到离地铁更近的地方|过年家里想让我主持晚会|露营时朋友爱放音乐但有人想安静
想把家里的闲置房间改成练舞室|跟合伙人对小店营业时间有争执|预约的场地被临时调整|社区电影节有人希望给老片配新音乐
读研后与本科导师联系变少|老同事邀我回去帮忙带新人|跨城市合唱排练如何分组|在画室里要不要公开未完成的习作
报名公园观鸟活动的人突然翻倍|打算把线上兴趣群办成线下见面会|大学室友想一起去参加校庆|自家小院有棵老树挡住了采光
一起做手帐的朋友突然不回消息|和邻居谈共享车位总约不到时间|给老照片做数字档案，家人担心公开|亲戚过来暂住，家里孩子不适应
同事介绍的读书搭子阅读节奏不一样|想去社区教老人用智能手机|老房子装修风格全家意见不合|安排团队新人的第一次展示
要不要继续坚持每天发一篇随笔|准备去外地看演唱会同行人放鸽子|打算给家里的狗报名趣味比赛|闺蜜要我帮她筹办惊喜聚会
参加校园辩论队但不想当一辩|独立乐队要不要用方言写歌|想给以前的班主任写一封信|朋友邀请合写旅行攻略但想法完全不同
竞选业余球队领队|游泳搭子想把周末活动改到清晨|学院办跳蚤市场摊位怎么排|想和表弟一起学一门外语
给家庭聚会安排互动游戏|合租屋养绿植总被挪位置|书法比赛要不要交新尝试的作品|家里人对整理旧照片的方式有争议
和舍友约定互相督促早起但效果不好|组织包饺子活动大家口味不一样|朋友邀我一起主持社区电台|做校园导览，路线太长怎么选
刚学吉他要不要参加露天演出|换新团队后工作汇报没人接话|参加乡村夏令营想设计新课程|老朋友想让我介绍其他人给他认识
搬家后要不要继续参加原来的跑团|公益市集遇到下雨要不要改期|小组作业该不该找老师协调分工|师兄想拉我一起做翻译项目
一起办家庭音乐会但长辈不支持|烘焙社要不要增加体验课|外地朋友想在我家借宿一周|离职前想跟团队好好告别
好朋友不愿一起拍毕业照|亲子旅行到底听谁安排|社交平台改名后老粉丝找不到我|同事想把例会改成写周报
排话剧时导演想换掉我设计的道具|比赛前临时换了双打搭档|要不要把家族故事写成小说|同学对毕业纪念册的设计有分歧
""".strip().replace("\n", "|").split("|")
_CITIES = "珠海 广州 北京 深圳 杭州 南京 成都 长沙 天津 苏州 重庆 武汉 厦门 青岛 福州 宁波 昆明 南宁 济南 西安 贵阳 大连 南昌 海口 常州 洛阳 汕头 泉州".split()
_STYLES = ("起初犹豫，后来补充一个现实限制", "口语，追问时换一个角度", "先试着自己解，接着质疑一种过头的解释",
           "有点着急，最后想要一句能直接说出口的话", "中途更正一件事，助手相应调整建议", "喜欢追问依据，能接受两种可能",
           "开始只问一句，逐渐交代事情来龙去脉", "追问如果条件反过来该怎么想")
_SYSTEM = """写一小段有来有回的《周易》咨询。q 是来访者本人，a 是懂古文、善于倾听的解读者。像两个人在手机上聊一件具体的小事，短问短答，自然随性。
第一问开头的个人信息、占得的卦和第一答开头的原文都已另行排印。这里只写接下来的对话。q1 直接说事情，a1 抓住爻辞里的一个词或意象，换成生活中的比喻，引出具体建议。后续每一问都带来一点变化，答话也随之调整。
贴近对方说过的事，把象征和现实依据分清。没有确定的预言，不作生辰推断，不另外排卦或引别的经文。只讨论给出的爻辞。最后要有实在的回应。
对话节奏示例（另一个主题）：
q1：读书会只来了三个人，还要继续吗
a1：水要从井里汲上来才解渴。先看看这三个人读完带走了什么，比数椅子更有用。
q2：他们倒是聊得挺开心，但场地贵啊
a2：那值得保留的是一起读书的时间。下次先借个小会议室，或者约在图书馆，省下场租再看看大家愿不愿意固定来。"""


def _profile(rng):
    name = rng.choice("陈林梁周王吴刘赵李张沈许黄方郑丁苏曹何韩孔徐高杨罗叶杜黎") + "".join(
        rng.sample("清雨皓晓晨颂源琪瑶瑾悠羽歆昕佳子睿婉正明宁景泽彤思琳祺桐嘉萱远安沐乐宸逸文璇毅华城", rng.choice((1, 2, 2))))
    born = datetime(1974, 1, 1) + timedelta(minutes=rng.randrange(33 * 365 * 1440))
    now = datetime(2026, 1, 1) + timedelta(minutes=rng.randrange(365 * 1440))
    city, here = rng.sample(_CITIES, 2)
    return dict(name=name, birth=born.strftime("%Y-%m-%d %H:%M"), birthplace=city,
                now=now.strftime("%Y-%m-%d %H:%M"), location=here)


def _intro(p, rng):
    return rng.choice((
        "我叫{name}，{birth}生在{birthplace}。人在{location}，现在是{now}。",
        "{now}，{location}。{name}，{birthplace}出生，生辰是{birth}。",
        "我在{location}，看了下时间是{now}。叫我{name}就好，我是{birth}在{birthplace}出生的。",
        "姓名 {name} / 出生 {birth} {birthplace} / 起卦 {now} {location}\n",
        "先把情况说一下，我是{name}，出生地{birthplace}，公历{birth}。问这事的时候在{location}，{now}。",
    )).format(**p)


def _opening(prefix, draw, question, order):
    # Keep formatting randomization independent of character and hexagram draws.
    if order == 0:
        return prefix + draw + question
    if order == 1:
        return prefix + question + "\n" + draw
    return question + "\n" + prefix.removeprefix("先把情况说一下，") + draw


def applications(book, seed, count, chat):
    """Balance hexagrams by design. Never derive predictions from a fictional person's data."""
    if not 0 <= count <= min(128, len(_SCENES)):
        raise ValueError("application_count_out_of_range")
    rng = Random(seed)
    layout = Random(f"zhouyi-layout:{seed}")
    scenes = rng.sample(_SCENES, len(_SCENES))
    deck = [n for _ in range(2) for n in rng.sample(range(1, 65), 64)]
    moving = {n: rng.sample(range(1, 7), 2) for n in range(1, 65)}
    for i, scene in enumerate(scenes[:count]):
        g = book.get(deck[i])
        pos = moving[g.number][i // 64]
        line, other = g.lines[pos - 1], book.changed(g.number, pos)
        person = _profile(rng)
        prefix = _intro(person, rng)
        draw = rng.choice(("我起到{g}卦，{y}动。", "这次是{g}卦，只动了{y}。", "占得{g}，动爻是{y}。")).format(
            g="《否》" if g.name == "否" else g.name, y=line.name)
        changed = "《否》" if other.name == "否" else other.name
        lead = rng.choice((
            f"《{g.name}》{line.quote}这一爻变后是{changed}卦。", f"{g.name}之{other.name}。{line.quote}",
            f"单看动爻，《{g.name}》{line.quote}变卦是{changed}。", f"从{g.name}变到{other.name}，先读《{g.name}》的爻辞。{line.quote}",
        ))
        turns = rng.choice((2, 3, 3, 4))
        brief = (f"写{turns}轮。事情是{scene}。来访者{rng.choice(_STYLES)}。"
                 f"这一爻的原文是《{g.name}》{line.quote}。从生活事件开始聊，不用自我介绍。")
        key = f"case-{i+1:03}"
        messages = chat(key, _SYSTEM, brief, turns)
        messages[0]["content"] = _opening(prefix, draw, messages[0]["content"], layout.randrange(3))
        messages[1]["content"] = lead + messages[1]["content"]
        yield {"id": key, "branch": "consultation", "messages": messages,
               "metadata": {"fictional": True, "profile": person, "scene": scene,
                            "hexagram": g.number, "position": pos, "changed": other.number,
                            "start": line.start, "end": line.end}}


def generate(source, *, seed, options, chat):
    book = parse_zhouyi(source)
    if not options.get("study", True) and (options.get("model_questions") or not options.get("cases", 128)):
        raise ValueError("branch_invalid_options")
    count = options.get("cases", 128)
    cases = applications(book, seed, count, chat)
    if not options.get("study", True):
        yield from cases
        return
    from .zhouyi_study import study_records
    study = study_records(book, seed, ask=chat.text if options.get("model_questions") else None)
    exercises = sum(2 * len(g.lines) + 1 for g in book.gua)
    yield from interleave(study, cases, count, len(book.chapters), exercises)


def interleave(study, cases, count, chapters, exercises):
    """Space readings and consultations through the exercises without buffering the book."""
    study, cases = iter(study), iter(cases)
    passages = [next(study) for _ in range(chapters)]
    used = read = 0
    for i, exercise in enumerate(study):
        if used < count and i >= used * exercises // count:
            yield next(cases)
            used += 1
        if read < chapters and i >= read * exercises // chapters:
            yield passages[read]
            read += 1
        yield exercise
    yield from passages[read:]
    yield from cases
