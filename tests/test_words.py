"""认错的词 (words.py): corrected once, right from then on."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import word_lists
from voiceclaude import paths, text, words


class Case(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(paths, "HOME_DIR", Path(tempfile.mkdtemp()))
        p.start()
        self.addCleanup(p.stop)
        word_lists.use(self)

    def keep(self, *pairs):
        for heard, means in pairs:
            ok, said = words.keep(heard, means, now=lambda: 1000.0)
            self.assertTrue(ok, said)

    def rows(self):
        return [(r["heard"], r["means"]) for r in words.load()]


class RightTests(Case):
    def same(self, *sentences, given=None):
        for s in sentences:
            self.assertEqual(words.right(s, given), s)

    def test_nothing_is_remembered(self):
        with mock.patch.object(words.sounds, "_get", side_effect=AssertionError("the lists are not needed")):
            self.same("", "帮我查一下裴听兰的资料。")
            self.assertEqual(words.right("用Cloud写", {"Cloud": "Claude"}), "用Claude写")

    def test_the_same_word_again(self):
        self.keep(("裴听兰", "裴听澜"), ("deep sick", "DeepSeek"), ("Q文", "Qwen"))
        self.assertEqual(words.right("帮我查一下裴听兰的资料。"), "帮我查一下裴听澜的资料。")
        self.assertEqual(words.right("Deep  Sick和deepsick，还有q文。"), "DeepSeek和DeepSeek，还有Qwen。")

    def test_the_same_name_misheard_in_another_way(self):
        self.keep(("裴听兰", "裴听澜"), ("codeex", "Codex"))
        for heard in ("裴婷兰", "裴听蓝", "陪听栏", "裴庭岚"):
            self.assertEqual(words.right(f"帮我查一下{heard}的资料"), "帮我查一下裴听澜的资料", heard)
        self.assertEqual(words.right("打开codex和Kodex"), "打开Codex和Codex")

    def test_other_words_stay(self):
        self.keep(("的雾", "得物"), ("章维", "章伟"), ("cloud", "Claude"), ("陈工", "程工"))
        self.same("我的物品在哪", "这是我的误会", "你的屋子真大", "iCloud里的照片", "cloudflare的设置", "他陈恭敬地说", "没有什么成功的办法", "把图标放大一点")
        self.same("我们明天去开会", "Loud music", "close the door", "这张维修单", "开张维持不了")

    def test_what_only_sounds_like_it(self):
        """The recognizer has written these rightly."""
        for heard, means, *sentences in (
                ("何平", "何萍", "我下楼去喝瓶水"), ("贾单", "贾丹", "帮我填一张请假单"), ("金雷", "金磊", "你最近累不累"), ("高飞", "高菲", "别把我电脑搞废了", "高费用的项目先停掉"),
                ("赵公", "赵工", "帮我找工作"), ("胡闻", "胡文", "用户问这个怎么弄"), ("李墙", "李强", "他能力强"), ("方元", "方圆", "放原来的地方"),
                ("石佳奇", "石佳琪", "这是佳琪写的", "明天是佳琪的生日"), ("赵莉", "赵丽", "帮我找李总签字"), ("何遥", "何瑶", "和姚经理确认时间"),
                ("卫欣", "魏欣", "打开微信", "把文件发到微信群里"), ("魏伯", "魏波", "发一条微博"), ("朱建", "朱健", "把主键改成自增的"), ("王鸿", "王宏", "请一个网红来直播"),
                ("github", "GitHub", "推到gitlab上"), ("GPO", "GPU", "用CPU跑"), ("cloude", "Claude", "存到cloud里")):
            words.files.write_json(words.file(), [])
            self.keep((heard, means))
            self.same(*sentences)

    def test_misheard_in_another_way_between_other_words(self):
        for heard, means, raw, now in (("建全", "鉴权", "你觉得剑全怎么样", "你觉得鉴权怎么样"), ("张伟", "章伟", "把文件发给张维", "把文件发给章伟"), ("张维", "章伟", "张维和我说了", "章伟和我说了"),
                                       ("郑凯文", "郑楷文", "郑凯文明天请假", "郑楷文明天请假"), ("通一", "通义", "你会用通一千问吗", "你会用通义千问吗"), ("雨雀", "语雀", "打开玉雀", "打开语雀"), ("转路组", "转录组", "专录组的结果出来了", "转录组的结果出来了"),
                                       ("余波", "于波", "请于播来一下", "请于波来一下"), ("江一鸣", "姜奕铭", "关于江益鸣谢一份介绍", "关于姜奕铭谢一份介绍")):
            words.files.write_json(words.file(), [])
            self.keep((heard, means))
            self.assertEqual(words.right(raw), now)

    def test_a_word_of_its_own_that_the_user_wants_changed(self):
        """However often it stands in other texts; but not in the middle of another word."""
        self.keep(("公式", "公示"), ("权力", "权利"), ("的物", "得物"), ("张维", "章伟"))
        self.assertEqual(words.right("请在表格里加上公式这一行"), "请在表格里加上公示这一行")
        self.assertEqual(words.right("权力明天到期，去的物看看"), "权利明天到期，去得物看看")
        self.same("我的物品在哪", "这张维修单")

    def test_a_number_behind_it(self):
        self.assertEqual(words.right("用cloud3.5写，不用cloudy", {"Cloud": "Claude"}), "用Claude3.5写，不用cloudy")
        self.keep(("kimi k2", "Kimi K2"))
        self.assertEqual(words.right("用kimi k2，不用kimi k20"), "用Kimi K2，不用kimi k20")

    def test_a_name_beside_a_word_that_holds_the_sentence_together(self):
        self.keep(("张维", "章伟"))
        self.assertEqual(words.right("张维和李雷在张维的办公室，跟张维说一声"), "章伟和李雷在章伟的办公室，跟章伟说一声")  # not 维和

    def test_what_is_right_already_stays_and_gets_its_capitals(self):
        self.keep(("派森", "Python"), ("裴听兰", "裴听澜"))
        self.assertEqual(words.right("裴听澜用python，不用PYTHON2"), "裴听澜用Python，不用PYTHON2")

    def test_two_names_that_sound_the_same(self):
        self.keep(("张维", "章伟"), ("张薇", "张唯"))
        self.assertEqual(words.right("张维和张薇"), "章伟和张唯")
        self.same("还有张为")  # which of them? as it was heard

    def test_left_as_it_is_heard(self):
        self.keep(("裴听兰", "裴听澜"), ("裴婷兰", "裴婷兰"), ("Cloud", "Cloud"))
        self.assertEqual(words.right("裴婷兰和裴听兰用cloud", {"Cloud": "Claude"}), "裴婷兰和裴听澜用Cloud")

    def test_the_configuration_file_goes_by_whole_words(self):
        given = {"Cloud": "Claude", "cloud code": "Claude Code", "派森": "Python", " ": "x", "": "y"}
        self.assertEqual(words.right("cloud里装cloud  code和派森", given), "Claude里装Claude Code和Python")
        self.same("iCloud和cloudflare", given=given)
        self.assertEqual(words.right("我的物品", {"的物": "得物"}), "我得物品")  # to the letter
        self.keep(("派森", "派神"))  # the user's own word counts
        self.assertEqual(words.right("派森", given), "派神")

    def test_nothing_is_put_right_twice(self):
        self.keep(("飞叔", "飞书"), ("飞数", "肺数"))
        self.assertEqual(words.right("a", {"a": "b", "b": "c"}), "b")

    def test_only_what_the_configuration_file_says(self):
        self.keep(("裴听兰", "裴听澜"))
        self.assertEqual(words.right("裴听兰用Cloud", {"Cloud": "Claude"}, learned=False), "裴听兰用Claude")

    def test_a_phrase_is_understood_as_it_was_heard(self):
        words.files.write_json(words.file(), [{"heard": "新对话", "means": "新队话", "at": 1}])
        self.assertEqual(text.fixed_phrase("新对话"), "new_chat")
        self.same("新对话", "再见")
        self.assertEqual(words.right("那个新对话很长"), "那个新队话很长")

    def test_without_the_lists_only_the_very_same_spelling(self):
        self.keep(("裴听兰", "裴听澜"), ("codeex", "Codex"))
        word_lists.none(self)
        self.assertEqual(words.right("裴听兰和裴婷兰用codeex和codexx"), "裴听澜和裴婷兰用Codex和codexx")
        self.assertEqual([tuple(p) for p in words.taught("帮我查一下陆之遥的资料", "帮我查一下陆知遥的资料")], [("陆之", "陆知", "part")])


class TaughtTests(Case):
    def learns(self, raw, now, *pairs, given=None):
        self.assertEqual([tuple(p) for p in words.taught(raw, now, given)], [(p + ("",))[:3] for p in pairs], raw)

    def test_a_name_is_taken_whole(self):
        self.learns("帮我查一下裴听兰的资料", "帮我查一下裴听澜的资料", ("裴听兰", "裴听澜"))
        self.learns("请江一鸣来一下", "请姜奕铭来一下", ("江一鸣", "姜奕铭"))
        self.learns("张伟明天来吗", "章伟明天来吗", ("张伟", "章伟"))
        self.learns("找听兰问问", "找听澜问问", ("听兰", "听澜"))
        self.learns("老陈说好", "老程说好", ("老陈", "老程"))
        self.learns("让陈工来", "让程工来", ("陈工", "程工"))
        self.learns("帮我查一下沈之明天上午有没有空", "帮我查一下沈知微明天上午有没有空", ("沈之", "沈知微"))
        self.learns("把合同发给法务部小田", "把合同发给法务部小天", ("小田", "小天"))

    def test_whatever_stands_beside_it(self):
        for raw, now, heard, means in (
                ("把裴听兰加到表格里", "把裴听澜加到表格里", "裴听兰", "裴听澜"), ("林清扬到了没有", "林清杨到了没有", "林清扬", "林清杨"),
                ("约刘经理", "约柳经理", "刘经理", "柳经理"), ("报告交给李老师", "报告交给黎老师", "李老师", "黎老师"),
                ("上次蜜等怎么办", "上次幂等怎么办", "蜜等", "幂等"), ("放到飞叔上", "放到飞书上", "飞叔", "飞书"),
                ("裴听兰组里还有谁", "裴听澜组里还有谁", "裴听兰", "裴听澜"), ("谷歌方子轩来了", "谷歌方梓萱来了", "方子轩", "方梓萱"),
                ("给裴听兰发个邮件", "给裴听澜发个邮件", "裴听兰", "裴听澜"), ("陆晚情和我一起去", "陆晚晴和我一起去", "陆晚情", "陆晚晴"),
                ("许嘉怡和我一起去", "许佳怡和我一起去", "许嘉怡", "许佳怡"), ("让张威达改一下", "让张伟达改一下", "张威达", "张伟达"),
                ("查一下丁牧言的资料", "查一下丁沐言的资料", "丁牧言", "丁沐言"), ("鹿明智造那边回复了吗", "鹿鸣智造那边回复了吗", "鹿明智造", "鹿鸣智造"), ("打开小额通看一下", "打开小鹅通看一下", "小额通", "小鹅通"),
                ("明天去徐家会开会", "明天去徐家汇开会", "徐家会", "徐家汇"), ("做一张考情表", "做一张考勤表", "考情表", "考勤表"),
                ("把合同发给王老师", "把合同发给汪老师", "王老师", "汪老师"), ("找李处长签字", "找黎处长签字", "李处长", "黎处长"), ("跟余阿姨确认一下", "跟于阿姨确认一下", "余阿姨", "于阿姨"),
                ("王志强来了吗", "汪志强来了吗", "王志强", "汪志强"), ("找张总经理签字", "找章总经理签字", "张总经理", "章总经理"), ("请隔壁组郭静来一下", "请隔壁组郭婧来一下", "郭静", "郭婧"),
                ("要审彪叔的钱", "要审标书的钱", "彪叔", "标书"), ("看陆之瑶写的", "看陆知遥写的", "陆之瑶", "陆知遥"), ("做个考请表", "做个考勤表", "考请表", "考勤表"), ("坐石路车", "坐十路车", "石路车", "十路车"),
                ("帮我约张哥吃饭", "帮我约章哥吃饭", "张哥", "章哥"), ("小王总说可以", "小汪总说可以", "小王", "小汪")):
            self.learns(raw, now, (heard, means))
        self.learns("去查长征的资料", "去查常征的资料", ("长征", "常征", "part"))
        self.learns("发一下每州总结", "发一下每周总结", ("每州", "每周"))  # (no 周总)
        self.learns("那张公式贴出来了", "那张公示贴出来了", ("公式", "公示", "word"))
        self.learns("帮郑之薇看看", "帮沈知微看看", ("郑之薇", "沈知微", "part"))

    def test_words_of_every_kind(self):
        for heard, means in (("密等", "幂等"), ("竣公宴收", "竣工验收"), ("派森", "Python"), ("克劳德", "Claude"), ("deep seek", "DeepSeek"), ("codeex", "Codex"),
                             ("拉tx", "LaTeX"), ("Q文", "Qwen"), ("Q one", "Qwen"), ("excel", "Excel"), ("gpt", "GPT"), ("5月天", "五月天")):
            self.learns(f"给我讲讲{heard}的用法", f"给我讲讲 {means} 的用法", (heard, means))

    def test_a_word_of_its_own_is_for_the_user_to_say(self):
        self.learns("公式已经贴出来了", "公示已经贴出来了", ("公式", "公示", "word"))
        self.learns("把dog装上", "把Docker装上", ("dog", "Docker", "word"))
        self.learns("做个cat检查", "做个CAT检查", ("cat", "CAT", "word"))
        self.learns("约一下微信", "约一下魏欣", ("微信", "魏欣", "word"))
        for heard, means in (("CPU", "GPU"), ("DNA", "RNA"), ("GitLab", "GitHub"), ("gitlab", "GitHub"), ("npm", "pnpm"), ("VSQ", "VS Code"), ("gyh", "GitHub"), ("getHub", "GitHub")):
            self.learns(f"给我讲讲{heard}的用法", f"给我讲讲{means}的用法", (heard, means, "word"))
        self.learns("张伟和张伟都要来", "张伟和章伟都要来", ("张伟", "章伟", "word"))  # there are two of them
        self.learns("张伟来了\n叫上张伟", "章伟来了\n叫上张伟", ("张伟", "章伟", "word"))
        self.keep(("章维", "章伟"))
        self.learns("找一下章伟的电话", "找一下张玮的电话", ("章伟", "张玮", "word"))  # another one, who is remembered
        self.learns("今天去买点东西", "今天去埋点东西", ("买点", "埋点", "part"))
        self.learns("今天去买点东西，买点水", "今天去埋点东西，买点水", ("买点", "埋点", "part"))

    def test_what_does_not_sound_like_it(self):
        """Only the user can tell: asked about where they correct a sentence (switchboard.fix_words), not when they send another one."""
        for heard, means in (("毕成燕", "厉承彦"), ("reund", "Grafana"), ("len", "Blender")):
            self.learns(f"帮我查一下{heard}的资料", f"帮我查一下{means}的资料", (heard, means, "part"))
        self.learns("毕成燕问reund什么时候能好", "厉承彦问Grafana什么时候能好", ("毕成燕", "厉承彦", "part"), ("reund", "Grafana", "part"))
        self.learns("请毕成燕今天把reund升级好，写到苹果里", "请厉承彦今天把Grafana升级好，写到飞书里")  # three places: another sentence
        self.learns("把它改成红色", "把它改成蓝色")
        self.learns("用外包写", "用Grafana写", ("外包", "Grafana", "part"))
        self.learns("用Supercalifragilistic写", "用Grafana写")  # (longer than a name)

    def test_a_change_of_mind_teaches_nothing(self):
        for raw, now in (("我说的是苹果", "我说的是香蕉"), ("用微信发给我", "用微信发给他"), ("请三点开会", "请四点开会"), ("去三楼找他", "去四楼找他"), ("还剩一点", "还剩七点"), ("用V3吧", "用V4吧"), ("他说的地方在那里", "她说的地方在哪里"),
                         ("发给老板", "发给老师"), ("明天开会", "后天开会"), ("今天的天气很好我们去公园玩吧", "把上次的报告发给我看看"), ("一样的话", "一样的话"),
                         ("二零二六年", "2026年"), ("再说一次", "在说一次"), ("", "什么"), ("什么", ""), ("看看iPhone15的价格", "看看iPhone的价格"), ("用Python3写", "用Python写"),
                         ("open the door", "Open the door"), ("I said Open it", "I said open it"), ("打开淘宝", "打开支付宝"), ("打开微信", "把闹钟关掉")):
            self.learns(raw, now)

    def test_another_sentence_teaches_nothing(self):
        """What is typed after 撤回重说 may be about something else, short or long."""
        for raw, now in (("帮我写个总结", "帮我查一下天气"), ("打开设置", "帮我查一下机票"), ("合同在哪", "公司地址呢"), ("这句话是什么意思", "这首歌叫什么"),
                         ("帮我查一下明天的天气", "解释一下为什么冬天的静电比夏天多，用小学生能听懂的话来说，不要超过两百个字，最好举一个日常生活里的例子")):
            self.learns(raw, now)
            self.assertFalse(words.still(raw, now), raw)
        for raw, now in (("飞叔", "飞书"), ("将尹明来", "姜奕铭来"), ("用吉特哈布", "用GitHub"), ("帮我查一下裴听兰", "帮我查一下裴听澜，要最近的")):
            self.assertTrue(words.still(raw, now), raw)

    def test_what_else_was_written_does_not_matter(self):
        self.learns("帮我查一下裴听兰", "帮我查一下裴听澜，要最近的", ("裴听兰", "裴听澜"))
        self.learns("帮我查一下裴听兰", "帮我查一下裴听澜的电话号码", ("裴听兰", "裴听澜"))
        self.learns("帮我查一下裴听兰的资料", "帮我查一下裴听澜的资料，要最近三个月的，做成表格发给我，再附上图", ("裴听兰", "裴听澜"))
        self.learns("帮我查一下裴听兰得资料", "帮我查一下裴听澜的资料", ("裴听兰", "裴听澜"))
        self.learns("帮我查一下裴听兰那个人的资料", "帮我查一下裴听澜的资料", ("裴听兰", "裴听澜"))
        self.learns("裴听兰\n然后明天发给飞叔", "好的\n裴听澜\n然后明天发给飞书！", ("裴听兰", "裴听澜"), ("飞叔", "飞书"))

    def test_two_words_side_by_side(self):
        self.learns("把克劳德和dog装上", "把Claude和Docker装上", ("克劳德", "Claude"), ("dog", "Docker", "word"))
        self.learns("在吉特哈布上提个一休", "在 GitHub 上提个 issue", ("吉特哈布", "GitHub"), ("一休", "issue"))
        both = ("裴听兰", "裴听澜"), ("陆之遥", "陆知遥")
        for between in "、", "，", "。", " ", "和", "":
            self.learns(f"请裴听兰{between}陆之遥开会", f"请裴听澜{between}陆知遥开会", *both)
        self.learns("请裴听兰陆之遥开会", "请裴听澜、陆知遥开会", *both)
        self.learns("张伟李雷明天来", "章伟黎雷明天来", ("张伟", "章伟"), ("李雷", "黎雷"))
        self.learns("把张伟和李雷叫来", "把章伟和黎雷叫来", ("张伟", "章伟"), ("李雷", "黎雷"))

    def test_a_word_in_letters_right_beside_a_name(self):
        self.learns("把裴听兰克劳德的图放好", "把裴听澜Claude的图放好", ("裴听兰", "裴听澜"), ("克劳德", "Claude"))
        self.learns("请裴听兰Kodex开会", "请裴听澜Codex开会", ("裴听兰", "裴听澜"), ("Kodex", "Codex"))
        self.learns("让克劳德张伟来", "让Claude章伟来", ("克劳德", "Claude"), ("张伟", "章伟"))
        self.learns("打开kimy住手", "打开Kimi助手", ("kimy", "Kimi"), ("住手", "助手", "part"))

    def test_what_is_known_is_not_taught_again(self):
        self.keep(("裴听兰", "裴听澜"))
        self.learns("找裴婷兰和飞叔", "找裴听澜和飞书", ("飞叔", "飞书"))
        self.learns("用Cloud写", "用Claude写", given={"Cloud": "Claude"})

    def test_what_we_have_put_right_wrongly_is_left_alone(self):
        self.keep(("裴听兰", "裴听澜"))
        self.learns("帮我查一下裴婷兰的资料", "帮我查一下裴婷兰的资料", ("裴婷兰", "裴婷兰"))
        self.learns("照片在Cloud里", "照片在Cloud里", ("Cloud", "Cloud", "word"), given={"Cloud": "Claude"})
        self.learns("照片在Cloud里", "照片在别的地方", given={"Cloud": "Claude"})  # (not one piece)

    def test_what_cannot_be_kept_is_not_taught(self):
        self.learns("密码是abc12345", "密码是ABC12345")

    def test_plainly_misheard(self):
        self.assertTrue(words.plainly_misheard("裴听兰", "裴听澜"))
        for heard, means in (("公式", "公示"), ("苹果", "香蕉"), ("裴听澜", "裴听澜")):
            self.assertFalse(words.plainly_misheard(heard, means), heard)


class ListTests(Case):
    def test_kept_changed_and_dropped(self):
        self.assertEqual((words.load(), words.spoken()), ([], "还没有记着认错的词。"))
        self.assertEqual(words.keep(" 裴听兰 ", "裴听澜", now=lambda: 1000.0), (True, "以后「裴听兰」都写成「裴听澜」"))
        self.assertEqual(words.load(), [{"heard": "裴听兰", "means": "裴听澜", "at": 1000}])
        self.keep(("飞叔", "飞书"), ("陪听栏", "裴听澜"))
        self.assertEqual(words.spoken(), "记着 2 个词：裴听澜、飞书。")
        self.assertTrue(words.keep("飞数", "飞书", was="飞叔")[0])
        self.assertEqual(self.rows(), [("飞数", "飞书"), ("陪听栏", "裴听澜"), ("裴听兰", "裴听澜")])
        self.assertEqual(words.drop("飞数"), (True, "「飞数」不记了"))
        self.assertEqual(words.drop("飞数"), (False, "没有记着「飞数」。"))
        self.keep(("飞叔", "飞书"))
        self.assertEqual(words.keep("飞叔", "飞舒"), (True, "以后「飞叔」都写成「飞舒」，不再写成「飞书」"))
        self.assertEqual(words.drop("裴听澜"), (True, "「陪听栏」、「裴听兰」不再写成「裴听澜」"))  # as the model reads it in the sentence
        self.assertEqual(self.rows(), [("飞叔", "飞舒")])
        self.keep(("陪听栏", "裴听澜"))
        self.assertEqual(json.loads(words.file().read_text("utf-8"))[0]["heard"], "陪听栏")

    def test_the_name_is_written_in_another_way_after_all(self):
        self.keep(("裴听兰", "裴听澜"), ("裴听澜", "裴庭澜"))
        self.assertEqual(words.right("裴听兰和裴听澜"), "裴庭澜和裴庭澜")
        self.keep(("裴庭澜", "裴听澜"))  # and back
        self.assertEqual(words.right("裴听兰、裴听澜和裴庭澜"), "裴听澜、裴听澜和裴听澜")

    def test_taken_back(self):
        """不要, on the note that it is remembered now."""
        def learn(heard, means):
            before = []
            self.assertTrue(words.keep(heard, means, now=lambda: 2000.0, before=before)[0])
            return before
        self.assertEqual((learn("飞叔", "飞书"), words.take_back("飞叔", "飞书", []), self.rows()), ([], (True, "「飞叔」不记了"), []))
        self.keep(("裴听兰", "裴听澜"), ("陪听栏", "裴听澜"), ("派森", "Python"))
        rows = words.load()
        before = learn("裴听兰", "裴听岚")  # another one of that name
        self.assertEqual((before, words.right("裴听兰")), ([rows[2]], "裴听岚"))
        self.assertEqual((words.take_back("裴听兰", "裴听岚", before), sorted(self.rows()), words.load()[0]["at"]), ((True, "以后「裴听兰」都写成「裴听澜」"), sorted((r["heard"], r["means"]) for r in rows), 1000))
        before = learn("裴听澜", "裴庭澜")  # what led to it leads on, and back again
        self.assertEqual((len(before), words.right("陪听栏")), (2, "裴庭澜"))
        self.keep(("陪听栏", "陪庭兰"))  # (changed since)
        self.assertEqual(words.take_back("裴听澜", "裴庭澜", before)[0], True)
        self.assertEqual((words.right("裴听兰"), words.right("陪听栏")), ("裴听澜", "陪庭兰"))
        now = words.load()
        self.assertEqual((words.take_back("裴听兰", "裴听岚", []), words.take_back("没有", "这个", []), words.load()), ((True, ""), (True, ""), now))  # it stands for something else by now
        self.assertEqual((words.take_back("派森", "Python", [{"heard": ""}, {"x": 1}]), "派森" in dict(self.rows())), ((True, "「派森」不记了"), False))

    def test_what_cannot_be_kept(self):
        for heard, means, why in (("", "x", "两边"), ("x", " ", "两边"), ("裴", "陪", "至少两个字"), ("可以", "刻意", "别的意思"), ("说完了", "说晚了", "别的意思"),
                                  ("新对话", "x", "别的意思"), ("停停停", "x", "别的意思"), ("字" * 41, "x", "40 个字"), ("飞叔", "字" * 41, "40 个字"), ("开头是", "密码是 Abc123456", "密码")):
            ok, said = words.keep(heard, means)
            self.assertFalse(ok, heard)
            self.assertRegex(said, "^没有记：.*" + why)
        with mock.patch.object(words, "COUNT", 2):
            self.keep(("飞叔", "飞书"), ("裴听兰", "裴听澜"), ("飞叔", "飞舒"))
            self.assertIn("最多 2 个词", words.keep("派森", "Python")[1])
            self.assertTrue(words.keep("派森", "Python", was="飞叔")[0])

    def test_with_those_of_the_configuration_file(self):
        given = {"Cloud": "Claude", "派森": "Python"}
        self.keep(("派森", "派神"))
        self.assertEqual([(r["heard"], r["means"], r.get("given", False)) for r in words.listing(given)], [("派森", "派神", False), ("Cloud", "Claude", True)])
        self.assertEqual(words.spoken(given), "记着 2 个词：派神、Claude。")
        self.assertEqual(words.drop("cloud", given), (True, "以后「cloud」不改"))  # the file is the user's: not changed here
        self.assertEqual(words.right("用Cloud写", given), "用cloud写")
        self.assertEqual(words.spoken(given), "记着 1 个词：派神。")
        self.assertEqual(words.drop("cloud", given), (True, "以后「Cloud」都写成「Claude」"))  # as the file says, then
        self.assertEqual(words.right("用cloud写", given), "用Claude写")
        given = {"Cloud 9": "Claude"}
        self.assertTrue(words.keep("Clod", "Claude", was="Cloud 9", given=given)[0])  # its line in the file is for something else now
        self.assertEqual(words.right("Clod和Cloud 9", given), "Claude和Cloud 9")
        self.assertTrue(words.keep("Cloud 9", "Claude", was="Cloud 9", given=given)[0])
        self.assertEqual(words.right("Cloud 9", given), "Claude")

    def test_many_names_are_not_all_read_out(self):
        self.keep(*((f"飞叔{i}号", f"飞书{i}号") for i in range(9)))
        self.assertRegex(words.spoken(), "^记着 9 个词：(飞书.号、){7}飞书.号，还有别的，在设置的「认错的词」里。$")

    def test_the_lists_are_read_before_the_first_sentence(self):
        words.warm()
        self.assertIsNone(words.sounds._lists)  # nothing is remembered: not needed
        self.keep(("裴听兰", "裴听澜"))
        words.sounds._lists = None
        words.warm()
        self.assertIsNotNone(words.sounds._lists)

    def test_a_file_that_cannot_be_read(self):
        words.file().write_text("[{", "utf-8")
        self.assertEqual((words.load(), words.right("裴听兰")), ([], "裴听兰"))


if __name__ == "__main__":
    unittest.main()
