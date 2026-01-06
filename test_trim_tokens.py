
import sys
import os
import unittest

# Ensure path includes services/api for imports
# Prioritize services/api to avoid conflict with root lib
sys.path.insert(0, os.path.join(os.getcwd(), 'services/api'))

from lib.shared import trim_tokens, count_tokens

class TestTrimTokens(unittest.TestCase):

    def test_no_trim_needed(self):
        text = "Hello world"
        # "Hello world" is 11 chars * 0.5 * 1.1 = ~6 tokens. Limit 10.
        res = trim_tokens(text, limit=10)
        self.assertEqual(res, "Hello world")
        self.assertLessEqual(count_tokens(res), 10)

    def test_trim_suffix(self):
        # Create a long string.
        # "a" * 100 -> 100 * 0.5 * 1.1 = 55 tokens.
        text = "a" * 100
        limit = 10
        res = trim_tokens(text, limit=limit)

        self.assertTrue(res.endswith("..."))
        self.assertLessEqual(count_tokens(res), limit)
        print(f"\n[Suffix] Orig Len: {len(text)}, Result: '{res}', Tokens: {count_tokens(res)}")

    def test_trim_prefix(self):
        text = "b" * 100
        limit = 10
        res = trim_tokens(text, limit=limit, trim_beginning=True)

        self.assertTrue(res.startswith("..."))
        self.assertLessEqual(count_tokens(res), limit)
        print(f"\n[Prefix] Orig Len: {len(text)}, Result: '{res}', Tokens: {count_tokens(res)}")

    def test_cjk_handling(self):
        # CJK weight 1.3 * 1.1 = 1.43
        # 10 chars -> ~14.3 -> ceil -> 15 tokens
        text = "你好世界" * 10
        limit = 10
        res = trim_tokens(text, limit=limit)

        self.assertTrue(res.endswith("..."))
        self.assertLessEqual(count_tokens(res), limit)
        print(f"\n[CJK] Orig: {text[:20]}..., Result: '{res}', Tokens: {count_tokens(res)}")

    def test_exact_boundary(self):
        # Try to find a text that is close to boundary
        # "abc" -> 3 * 0.55 = 1.65 -> 2. limit 2.
        text = "abc"
        limit = 2
        res = trim_tokens(text, limit=limit)

        # "abc" is 2 tokens? 3*0.5*1.1 = 1.65 => ceil(1.65) = 2.
        # So "abc" should fit in 2 tokens logic matches?
        # Let's verify manually: count_tokens("abc") -> 2.
        self.assertEqual(res, "abc")

        # "abcd" -> 4*0.55 = 2.2 -> 3. Limit 2. Should trim.
        text2 = "abcd"
        res2 = trim_tokens(text2, limit=limit)
        self.assertNotEqual(res2, "abcd")
        self.assertLessEqual(count_tokens(res2), limit)
        print(f"\n[Boundary] 'abcd' limit=2 -> '{res2}'")

if __name__ == "__main__":
    unittest.main()
