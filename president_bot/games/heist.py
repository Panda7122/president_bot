"""搶劫行動規則，不依賴 Discord。目標都是 NPC，不會影響其他成員的錢。"""

from dataclasses import dataclass

from .casino import rng

# 角色: (圖示, 對應的能力)
ROLES = {"潛行者": ("🥷", "潛行"), "駭客": ("💻", "技術"), "強攻手": ("💪", "力量"), "車手": ("🚗", "駕駛")}
DRIVER = "車手"
ROLE_BONUS = 15
LICENSE_BONUS = 15  # 車手有駕照時，逃脫的額外加成
MAX_ALARMS = 2  # 失敗幾次就被捕
MIN_CHANCE, MAX_CHANCE = 15, 95


@dataclass(frozen=True)
class Target:
    name: str
    emoji: str
    crew: int  # 最少人數
    gear: int  # 每人的裝備費
    loot: int  # 每人的基本收穫
    difficulty: int  # 每關降低的成功率（%）


TARGETS = {
    t.name: t
    for t in (
        Target("便利商店", "🏪", 1, 100, 250, 0),
        Target("珠寶店", "💎", 2, 150, 550, 10),
        Target("中央銀行", "🏦", 3, 250, 1_300, 20),
    )
}


@dataclass(frozen=True)
class Option:
    text: str
    role: str  # 隊伍中有這個角色時提高成功率
    win: str
    lose: str


@dataclass(frozen=True)
class Event:
    text: str
    options: tuple[Option, Option, Option]  # 由穩健到冒險


@dataclass(frozen=True)
class Phase:
    """每個階段隨機遇到一個事件。第一和第三個選項由階段的主要角色執行。"""

    name: str
    emoji: str
    events: tuple[Event, ...]


# 三個選項的 (基本成功率, 收穫倍率)，單位都是 %
ODDS = ((70, 100), (55, 125), (40, 160))


def _event(text: str, *options: tuple[str, str, str, str]) -> Event:
    return Event(text, tuple(Option(*o) for o in options))


PHASES = (
    Phase("潛行", "🥷", (
        _event("門口有一台會轉動的監視器",
               ("算準時間從死角溜過去", "潛行者", "貼著牆溜了進去，沒有人發現", "慢了一步，被拍到半張臉"),
               ("讓監視器重播昨天的畫面", "駭客", "保全還在看昨天的空走廊", "畫面播成了卡通，保全起了疑心"),
               ("從屋頂垂降，順手拿走展示品", "潛行者", "像電影一樣落地，還多了一件戰利品", "繩子卡住，吊在半空中被看見")),
        _event("兩名警衛正在走廊巡邏",
               ("躲進置物櫃等他們走過", "潛行者", "警衛聊著宵夜走遠了", "在置物櫃裡打了噴嚏"),
               ("假扮成送宵夜的外送員", "車手", "警衛開心地收下雞排，還幫忙開門", "警衛說他沒有點餐"),
               ("跟在警衛背後摸走鑰匙", "潛行者", "整串鑰匙到手，後面的門都能開", "鑰匙掉在地上，響遍整條走廊")),
        _event("地板上布滿紅外線",
               ("慢慢從縫隙鑽過去", "潛行者", "身體柔軟得像貓一樣", "腰閃到了，碰到一條線"),
               ("扛起隊友丟過去關開關", "強攻手", "隊友完美落地，關掉了紅外線", "丟歪了，隊友撞上警鈴"),
               ("直接翻滾過去搶時間", "潛行者", "三個後空翻，多出時間裝袋", "翻到一半撞倒了花瓶")),
    )),
    Phase("駭客", "💻", (
        _event("金庫上了電子鎖",
               ("一組一組慢慢試密碼", "駭客", "密碼居然是 1234", "試錯太多次，系統鎖定"),
               ("偷看主管抽屜裡的便條紙", "潛行者", "便條紙上寫著密碼和老婆生日", "抽屜裡只有沒吃完的餅乾"),
               ("改寫程式，打開所有保險箱", "駭客", "所有保險箱同時打開了", "不小心打開了灑水系統")),
        _event("保全系統正在重新開機",
               ("趁空檔植入後門程式", "駭客", "保全系統現在聽你的", "跳出更新視窗，卡在 99%"),
               ("把整台主機拔走", "強攻手", "沒有主機就沒有警報，還能賣錢", "拔到了飲水機的插頭"),
               ("入侵帳務系統，多轉一筆錢", "駭客", "帳面多了好幾個零", "銀行傳來一則驗證碼簡訊")),
        _event("辦公室的電腦需要指紋辨識",
               ("用膠帶複製杯子上的指紋", "駭客", "嗶一聲就登入了", "複製到的是自己的指紋"),
               ("打給客服騙取臨時密碼", "車手", "客服親切地給了密碼，還祝你順心", "客服請你稍候，音樂播了十分鐘"),
               ("破解後下載全部機密資料", "駭客", "機密資料可以賣個好價錢", "下載到一堆長輩圖，還附病毒")),
    )),
    Phase("強攻", "💪", (
        _event("警衛隊長擋在金庫門口",
               ("從背後制伏他", "強攻手", "一招就讓他睡著了", "他以前是柔道國手"),
               ("關掉電燈趁黑繞過去", "潛行者", "燈亮的時候你們已經在金庫裡", "黑暗中踩到了他的腳"),
               ("正面單挑，搶走他的通行卡", "強攻手", "通行卡能打開貴賓室，收穫大增", "他按下了胸前的求救鈕")),
        _event("最後一道鐵門打不開",
               ("用油壓剪剪斷鎖頭", "強攻手", "喀嚓一聲，門開了", "油壓剪先斷了"),
               ("讓鐵門的馬達過熱", "駭客", "鐵門冒著煙自己升了起來", "鐵門降得更低了"),
               ("炸開它，連牆一起拆", "強攻手", "牆後面還有一間密室", "整棟樓都聽到了")),
        _event("保全人員正在趕來",
               ("搬櫃子堵住門口", "強攻手", "爭取到足夠的裝袋時間", "櫃子是紙做的"),
               ("廣播假消息把他們引開", "駭客", "全部保全都跑去頂樓了", "廣播到了全市的公車上"),
               ("衝出去把他們全部打倒", "強攻手", "五個人倒在地上，路上暢通無阻", "來的人比想像中多很多")),
    )),
    Phase("逃脫", "🚗", (
        _event("外面傳來警笛聲",
               ("熄掉車燈，從小巷開走", "車手", "警車從旁邊經過，沒有停下來", "小巷是死路"),
               ("棄車，混進夜市的人潮", "潛行者", "買了一份臭豆腐，悠閒地離開", "錢袋破了，鈔票灑了一地"),
               ("甩尾衝過封鎖線", "車手", "警車撞成一團，你們揚長而去", "輪胎被刺釘刺破了")),
        _event("高速公路被設下路障",
               ("提前下交流道繞路", "車手", "多花十分鐘，平安回家", "導航帶你們開到了警察局"),
               ("把紅綠燈全部改成綠燈", "駭客", "一路綠燈，警車全部卡在車陣裡", "紅綠燈全部變紅，自己也動不了"),
               ("加速飛越還沒完工的橋", "車手", "飛過去了，後車廂還撿到別人的贓款", "差了一公尺")),
        _event("警用直升機盯上了你們",
               ("開進隧道換一台車", "車手", "直升機還在追那台空車", "備用車沒有油"),
               ("搬起路邊招牌遮住車頂", "強攻手", "從空中看就像一間檳榔攤", "招牌還會發光"),
               ("在河堤上全速狂飆", "車手", "直升機油料不足，先回去了", "衝進了河裡，錢都濕了")),
    )),
)


def chance(choice: int, target: Target, police: int = 0, bonus: int = 0) -> int:
    """bonus 是角色、能力與道具的加成。"""
    return max(MIN_CHANCE, min(MAX_CHANCE, ODDS[choice][0] - target.difficulty - police + bonus))


class Heist:
    def __init__(
        self, target: Target, roles: dict[int, str], police: int = 0, tool: int = 0, shields: int = 0,
        bags: dict[int, int] | None = None, levels: dict[int, int] | None = None, licensed: set[int] | None = None,
    ):
        """roles 為每位隊員的角色，police 為警察局的加成，levels 是隊員在該角色對應能力的等級，licensed 是有駕照的隊員。

        道具：tool 提高每關成功率，shields 是能抵銷的失敗次數，bags 是各隊員多拿的收穫（%）。
        """
        self.tool, self.shields, self.bags, self.levels = tool, shields, bags or {}, levels or {}
        self.licensed = licensed or set()
        self.target, self.roles, self.police = target, roles, police
        self.events = [rng.choice(p.events) for p in PHASES]
        self.stage = self.alarms = 0
        self.multiplier = 100
        self.dropped = False  # 逃脫失敗，掉了一半的收穫

    @property
    def phase(self) -> Phase:
        return PHASES[self.stage]

    @property
    def event(self) -> Event:
        return self.events[self.stage]

    @property
    def caught(self) -> bool:
        return self.alarms >= MAX_ALARMS

    @property
    def done(self) -> bool:
        return self.caught or self.stage >= len(PHASES)

    def skill(self, user: int) -> int:
        """能力等級加上駕照的加成，駕照只在車手逃脫時有用。"""
        driving = self.phase is PHASES[-1] and self.roles[user] == DRIVER and user in self.licensed
        return self.levels.get(user, 0) + (LICENSE_BONUS if driving else 0)

    def performer(self, choice: int) -> int | None:
        """執行這個選項的隊員，同角色有多人時由加成最高的負責。"""
        able = [user for user, role in self.roles.items() if role == self.event.options[choice].role]
        return max(able, key=self.skill, default=None)

    def chance(self, choice: int) -> int:
        user = self.performer(choice)
        skill = 0 if user is None else ROLE_BONUS + self.skill(user)
        return chance(choice, self.target, self.police, skill + self.tool)

    def decide(self, votes: dict[int, int]) -> int:
        """多數決，平手時從最高票中隨機；沒有人投票則走最穩健的。"""
        if not votes:
            return 0
        counts = [list(votes.values()).count(i) for i in range(3)]
        return rng.choice([i for i, n in enumerate(counts) if n == max(counts)])

    def attempt(self, choice: int) -> bool:
        success = rng.randrange(100) < self.chance(choice)
        if success:
            self.multiplier = self.multiplier * ODDS[choice][1] // 100
        elif self.shields:
            self.shields -= 1
        else:
            self.alarms += 1
            self.dropped = self.phase is PHASES[-1]
        self.stage += 1
        return success

    @property
    def loot(self) -> int:
        """每人的收穫，不含背包加成。"""
        if self.caught:
            return 0
        return self.target.loot * self.multiplier // (200 if self.dropped else 100)

    def extra(self, user: int) -> int:
        """背包讓這位隊員多拿的金額。"""
        return self.loot * self.bags.get(user, 0) // 100

    def payout(self, user: int) -> int:
        """最後拿回的金額；成功時退還裝備費。"""
        return 0 if self.caught else self.target.gear + self.loot + self.extra(user)
