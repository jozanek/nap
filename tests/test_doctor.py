"""`nap doctor` on a made-up build folder (no Swift needed)."""
import contextlib
import io
import tempfile
import unittest

from nap import cli
from nap.swift import doctor

from .util import TABLE, add_module, make_root, priors_of, read, write, write_priors


class Doctor(unittest.TestCase):
    def setUp(self):
        self.root, self.args = make_root(tempfile.mkdtemp(), "wt-a")

    def test_the_hash_of_the_command_line_is_in_the_record(self):
        write_priors(self.root, self.args)
        before = read(priors_of(self.root))
        self.assertEqual(doctor.doctor(self.root, TABLE), [("M", "match")])
        self.assertEqual(read(priors_of(self.root)), before)

    def test_another_hash_in_the_record(self):
        write_priors(self.root, self.args + ["-DEXTRA"])
        self.assertEqual(doctor.doctor(self.root, TABLE), [("M", "no match")])

    def test_the_hash_must_be_in_the_record_exactly_once(self):
        h = write_priors(self.root, self.args)
        write(priors_of(self.root), h.encode(), "ab")
        self.assertEqual(doctor.doctor(self.root, TABLE), [("M", "no match")])

    def test_missing_record(self):
        self.assertEqual(doctor.doctor(self.root, TABLE), [("M", "no build record")])

    def test_unknown_option_is_reported(self):
        root, _ = make_root(tempfile.mkdtemp(), "wt-b", extra=["-no-such-option-xyz"])
        write(priors_of(root), b"x")
        self.assertEqual(doctor.doctor(root, TABLE), [("M", "unknown option")])

    def test_the_command_line_fails_if_one_module_does_not_match(self):
        def run():
            with contextlib.redirect_stdout(io.StringIO()) as out:
                return cli.main(["doctor", self.root]), out.getvalue().splitlines()[-1]

        write_priors(self.root, self.args)
        self.assertEqual(run(), (0, "All modules match."))
        add_module(self.root, "D", "lib_one", ["/lib-one/Sources/D/D.swift"])  # no build record
        code, last = run()
        self.assertEqual(code, 1)
        self.assertIn("Some modules do not match", last)


if __name__ == "__main__":
    unittest.main()
