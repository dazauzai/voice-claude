"""The desktop pet's pure parts (its mind is tested in test_pet_state): where it stands by a point without covering
it, what pet.json remembers, and the spoken phrases. No window is opened."""
import os
import tempfile
import unittest

os.environ["VOICECLAUDE_HOME"] = tempfile.mkdtemp()
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import pet, text  # noqa: E402


class PlaceTests(unittest.TestCase):
    def test_beside_a_point_not_on_it(self):
        x, y = pet.beside_cursor(500, 400, 200, 250, 1920, 1080)
        self.assertGreater(x, 500)
        self.assertGreater(y, 400)

    def test_flips_at_the_edges(self):
        x, y = pet.beside_cursor(1900, 1060, 200, 250, 1920, 1080)
        self.assertLess(x + 200, 1900)
        self.assertLess(y + 250, 1060)
        self.assertEqual(pet.beside_cursor(0, 0, 200, 250, 1920, 1080)[0], 40)


class MemoryTests(unittest.TestCase):
    def test_home_and_on_are_kept_together(self):
        self.assertIsNone(pet.load_home())
        self.assertTrue(pet.load_on())
        pet.save_home(10, 20)
        pet.save_on(False)
        self.assertEqual(pet.load_home(), (10, 20))
        self.assertFalse(pet.load_on())
        pet.save_home(30, 40)
        self.assertFalse(pet.load_on(), "saving the place must not forget the switch")


class PhraseTests(unittest.TestCase):
    def test_spoken(self):
        for s, key in {"桌宠过来": "pet_come", "好，桌宠回家": "pet_home", "别挡着": "pet_home", "收起桌宠": "pet_hide",
                       "桌宠出来": "pet_show", "桌宠呢": "pet_show"}.items():
            self.assertEqual(text.fixed_phrase(s), key, s)
        self.assertIsNone(text.fixed_phrase("桌宠能不能换个样子"))


if __name__ == "__main__":
    unittest.main()
