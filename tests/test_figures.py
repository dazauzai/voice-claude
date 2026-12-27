"""Numbers that were heard: the ones that the recogniser writes wrongly are put right from the same sentence in words only, and nothing else is touched.
data/figures.txt holds what it really made of sentences that our own voices said."""
import re
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from voiceclaude import asr, figures

HEARD = {part.split("\n", 1)[0]: [line.split("\t") for line in part.split("\n")[1:] if line]
         for part in (Path(__file__).parent / "data" / "figures.txt").read_text("utf-8").split("\n== ")[1:]}
DIGITS = "零一二三四五六七八九"


def words(n: int, two: bool = False) -> str:
    """208000 → 二十万零八千; two: 两 where one says it."""
    out = ""
    for size, unit in ((10**8, "亿"), (10**4, "万"), (1, "")):
        if part := n // size % 10**4:
            low = re.sub("零+", "零", "".join(DIGITS[d] + u if (d := part // s % 10) else "零" for s, u in ((1000, "千"), (100, "百"), (10, "十"), (1, "")))).strip("零")
            out += ("零" if out and part < 1000 else "") + low + unit
    out = out[1:] if out.startswith("一十") else out
    return re.sub("二(?=[百千万亿])", "两", out) if two else out


class RightTests(unittest.TestCase):
    def test_what_was_really_heard(self):
        self.assertGreater(len(HEARD["put right"]), 150)
        for written, spoken, wanted in HEARD["put right"]:
            with self.subTest(written=written, spoken=spoken):
                self.assertEqual(figures.right(written, spoken), wanted)

    def test_what_was_right_stays(self):
        self.assertGreater(len(HEARD["stays"]), 200)
        for written, spoken in HEARD["stays"]:
            with self.subTest(written=written, spoken=spoken):
                self.assertEqual(figures.right(written, spoken), written)

    def test_the_same_text_again(self):
        """From a recogniser that cannot leave the digits out."""
        for written in [row[0] for rows in HEARD.values() for row in rows]:
            self.assertEqual(figures.right(written, written.strip("。")), written.replace("1块5块", "1块5").replace("2块8块", "2块8").replace("2块5块", "2块5"))

    def test_amounts(self):
        for written, spoken, wanted in (
                ("剩下7万4。", "剩下七万四", "剩下74000。"), ("一共2100000。", "一共二十一万", "一共21万。"), ("卖了8亿。", "卖了八千万", "卖了8000万。"), ("卖了12000万。", "卖了一亿两千万", "卖了12000万。"),
                ("卖了1200万。", "卖了一亿两千万", "卖了1亿2000万。"), ("花了3万亿。", "花了两万亿", "花了2万亿。"), ("花了3亿。", "花了三十亿", "花了30亿。"), ("付80%。", "付百分之八", "付8%。"), ("付8。", "付百分之八点五", "付8。"),
                ("占100%。", "占百分之百", "占100%。"), ("便一8%。", "便一百分之八", "便一8%。"), ("便18%。", "便一百分之八", "便一8%。"), ("便一80。", "便一百分之八", "便一8%。"),
                ("是3%、5%、8%。", "是百分之三百分之五百分之八", "是3%、5%、8%。"), ("是3%、50%、8%。", "是百分之三百分之五百分之八", "是3%、5%、8%。"), ("卖了600。", "卖了六亿", "卖了6亿。"), ("卖了1.8亿。", "卖了十二亿五", "卖了1.8亿。"), ("卖了125。", "卖了十二亿五", "卖了12.5亿。"), ("量亿100万。", "量亿一千万", "量亿1000万。"), ("量亿100。", "量亿", "量亿100。"),
                ("是206年。", "是二〇二六年", "是2026年。"), ("尾号3。", "尾号三七", "尾号37。"), ("一共3块51。", "一共三块五一", "一共3块51。"), ("用windows11。", "用 windows 十", "用windows11。"), ("8月2号", "八月二十号", "8月20号"), ("8月25号", "八月二十号", "8月25号"), ("8月24号", "八月二十五号", "8月24号"),
                ("8月8号", "八月十八号", "8月18号"), ("便18%。", "便一百分之十八", "便一18%。"), ("Send 3 mails.", "send three mails", "Send 3 mails."), ("", "", ""), ("七万四。", "七万四", "七万四。"), ("12。", "", "12。"), ("", "十二", "")):
            with self.subTest(written=written, spoken=spoken):
                self.assertEqual(figures.right(written, spoken), wanted)

    def test_a_number_and_what_follows(self):
        """两千一个月 is two thousand a month, 二十一个人 are twenty-one."""
        for written, spoken, wanted in (
                ("2100个月", "两千一个月", "2000一个月"), ("2100的", "两千一的", "2100的"), ("21个人", "二十一个人", "21个人"), ("2一个人", "二十一个人", "21个人"), ("101个", "一百零一个", "101个"),
                ("300一晚", "三百一晚", "300一晚"), ("350晚", "三百五一晚", "350一晚"), ("351晚", "三百五一晚", "三百五一晚"), ("310晚", "三百一晚", "三百一晚"), ("3万，一旦", "三万一旦", "3万，一旦"),
                ("15000号打款", "一万五号打款", "15000号打款"), ("1500号打款", "一万五号打款", "1万5号打款"), ("900号打款", "九千五号打款", "九千五号打款"), ("3万15号付", "三万十五号付", "3万15号付"), ("3万1十5号付", "三万十五号付", "三万十五号付"),
                ("12年毕业", "一二年毕业", "12年毕业"), ("12楼", "一二楼", "一二楼"), ("3.45个", "三点四五个", "3.45个"), ("34楼", "三十四楼", "34楼"), ("35个", "三五个", "三五个"), ("23个", "两三个", "两三个"), ("2个", "两个", "2个"), ("8块1斤", "八块一斤", "8块1斤"),
                ("重3.51斤", "重三点五一斤", "重3.51斤"), ("重30千克", "重三百千克", "重300千克"), ("重300千克", "重三百千克", "重300千克"), ("用2万千瓦时", "用二十万千瓦时", "用20万千瓦时"),
                ("重3千克", "重三千克", "重3千克"), ("重500克", "重五千克", "重5000克"), ("一共30千个", "一共三百千个", "一共30千个"), ("9500二期", "九千五二期", "9500二期"), ("8500二期", "九千五二期", "九千五二期"), ("要780二楼", "要七八百二楼", "要七八百二楼")):
            with self.subTest(written=written, spoken=spoken):
                self.assertEqual(figures.right(written, spoken), wanted)

    def test_only_where_the_words_around_it_agree(self):
        for written, spoken in (("一共36.45元。", "一共三十六块四毛五"), ("身高1.7米8。", "身高一米七八"), ("给老王7000，给老李500。", "给老王和小李七万四给老李五百"), ("一二三", "四五六"), ("买了3个。", "麦乐三万四"), ("12箱水", "水")):
            with self.subTest(written=written):
                self.assertEqual(figures.right(written, spoken), written)
        self.assertEqual(figures.right("张三欠5000，李四欠7000。", "张三倩五千利四倩七万四"), "张三欠5000，李四欠74000。", "one character heard as another, as many of them")

    def test_two_numbers_with_a_sign_between_them(self):
        self.assertEqual(figures.right("分别是12000、2000、3000。", "分别是一万二两万六三万八"), "分别是12000、26000、38000。")
        self.assertEqual(figures.right("是9500，二楼更贵。", "是九千五二楼更贵"), "是9500，二楼更贵。")
        self.assertEqual(figures.right("是9000，二楼更贵。", "是九千五二楼更贵"), "是9500，二楼更贵。")
        self.assertEqual(figures.right("是1206、130。", "是一二零六一三零七"), "是1206、1307。")
        self.assertEqual(figures.right("是9、8。", "是一二三"), "是9、8。", "12 and 3, or 1 and 23?")
        self.assertEqual(figures.right("是12，" * 30, "是" + "一二" * 30), "是12，" * 30)

    def test_a_long_one_is_quick(self):
        """However many numbers are beside each other: it does not try all the ways to take them apart."""
        for n in (5, 12, 40, 200):
            self.assertIn("7", figures.right("、".join(["7000"] * n), "七万四" * n))


class ValueTests(unittest.TestCase):
    def test_all_sizes(self):
        for n in (*range(1, 2300), *range(9990, 10120), *(k * 10**p + q for p in range(4, 12) for k in (1, 2, 12, 20, 105, 1010) for q in (0, 1, 20, 300, 4005, 12000) if k * 10**p + q < 10**12)):
            for two in (False, True):
                said = words(n, two)
                self.assertEqual(figures.value(said), n, said)
                self.assertEqual(figures.right(f"花了{figures._written(said)}。", f"花了{said}"), f"花了{figures._written(said)}。")

    def test_the_loose_end(self):
        for said, n in (("七万四", 74000), ("两千二", 2200), ("一百二", 120), ("两万三千五", 23500), ("四十六万三", 463000), ("一亿八", 1.8 * 10**8), ("三千五百六", 3560), ("十二", 12), ("三万零五", 30005), ("一百十五", 115), ("二十万零八千", 208000)):
            self.assertEqual(figures.value(said), n, said)

    def test_not_one_number(self):
        for said in ("", "零", "七八百", "三四十", "一万二两万六", "九千五二", "万一", "百", "三百五千", "三百零万", "一百二万", "三万十五", "三万零", "两亿三亿", "两亿三千亿", "两万三千万", "三百五百", "五一", "三点五", "35"):
            self.assertIsNone(figures.value(said), said)


class Stream:
    def __init__(self):
        self.options, self.sound, self.result = {}, None, SimpleNamespace(text="")

    def set_option(self, name, value):
        self.options[name] = value

    def accept_waveform(self, rate, samples):
        self.sound = samples


class HeardTwiceTests(unittest.TestCase):
    """asr.Recognizer, with a model that is only imitated."""

    def setUp(self):
        with mock.patch.object(asr.sherpa_onnx, "OfflineRecognizer"):
            self.r = asr.Recognizer()
            self.model = self.r.get()
        self.streams, self.written, self.spoken = [], " 剩下7000，先不要动。", "剩下七万四先不要动"
        self.model.create_stream = lambda: self.streams.append(Stream()) or self.streams[-1]
        self.model.decode_stream = self.decode
        self.sound = np.ones(10, np.float32)

    def decode(self, stream):
        self.assertTrue(self.r.lock.locked())
        stream.result.text = self.spoken if stream.options == {"use_itn": "0"} else self.written

    def test_a_number_is_put_right(self):
        self.assertEqual(self.r.transcribe(self.sound), "剩下74000，先不要动。")
        self.assertEqual([s.options for s in self.streams], [{}, {"use_itn": "0"}])
        self.assertTrue(all(s.sound is self.sound for s in self.streams))

    def test_once_is_enough(self):
        self.assertEqual(self.r.transcribe(self.sound, sure=False), "剩下7000，先不要动。", "the words while you talk")
        self.written = "剩下的先不要动。"
        self.assertEqual(self.r.transcribe(self.sound), "剩下的先不要动。", "no digits in it")
        self.assertEqual(len(self.streams), 2)

    def test_the_sentence_is_never_lost(self):
        """Whatever goes wrong when it is looked at once more."""
        for name, what in (("set_option", mock.Mock(side_effect=AttributeError)), ("accept_waveform", mock.Mock(side_effect=[None, RuntimeError]))):
            with self.subTest(name), mock.patch.object(Stream, name, what), self.assertLogs(asr.log, "ERROR"):
                self.assertEqual(self.r.transcribe(self.sound), "剩下7000，先不要动。")
        with mock.patch.object(figures, "right", side_effect=ValueError), self.assertLogs(asr.log, "ERROR"):
            self.assertEqual(self.r.transcribe(self.sound), "剩下7000，先不要动。")
        self.assertFalse(self.r.lock.locked())

    def test_a_model_that_only_writes_digits(self):
        self.spoken = self.written
        self.assertEqual(self.r.transcribe(self.sound), "剩下7000，先不要动。")

    def test_when_it_cannot_hear_at_all(self):
        self.model.decode_stream = mock.Mock(side_effect=RuntimeError("no memory"))
        with self.assertRaises(RuntimeError):
            self.r.transcribe(self.sound)
        self.assertEqual(self.model.decode_stream.call_count, 1)

    def test_several_at_once(self):
        got = []
        threads = [threading.Thread(target=lambda: got.append(self.r.transcribe(self.sound))) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(got, ["剩下74000，先不要动。"] * 6)


if __name__ == "__main__":
    unittest.main()
