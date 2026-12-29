"""Only direct tests with a distinct, fully qualified TRX owner identify a new source file."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.evidence.trx import TrxParser, new_test_owners


class TrxSourcesTest(unittest.TestCase):
    def test_same_short_name_in_another_namespace_cannot_borrow_a_passing_method(self):
        data = b"""<TestRun>
          <Results><UnitTestResult testId="1" testName="Adds" outcome="Passed"/></Results>
          <TestDefinitions><UnitTest id="1"><TestMethod className="Checkout.Pricing" name="Adds"/></UnitTest></TestDefinitions>
          <ResultSummary outcome="Passed"><Counters total="1" executed="1" passed="1" failed="0"/></ResultSummary>
        </TestRun>"""
        owner = TrxParser().parse(data).suites[0].cases[0].identity.classname
        source = "public class Pricing { [Fact] public void Adds() {} }"
        self.assertIn(owner, new_test_owners("namespace Checkout; " + source))
        self.assertNotIn(owner, new_test_owners("namespace Order; " + source))
        self.assertEqual(new_test_owners(source), {"Pricing"})

    def test_only_owners_that_declare_a_test_in_their_own_scope(self):
        source = """
        namespace Shop { namespace Tests {
            class Fixture { [SetUp] public void Prepare() {} }
            public record FeeTests { [Xunit.Theory] [InlineData(1)] public void Fee(int n) => Check(n); }
        }}
        namespace Other.Tests {
            [TestClass] public sealed class Cart { [TestMethod] public async Task Sum() {} }
            class Builder { private int[] data = []; }
        }
        """
        self.assertEqual(new_test_owners(source), {"Shop.Tests.FeeTests", "Other.Tests.Cart"})

    def test_comments_literals_and_fixture_metadata_are_not_tests(self):
        source = '''
        // public class Mock { [Fact] public void A() {} }
        /*namespace Ghost { class Nope { [Test] public void B() {} } }*/
        namespace Tax.Tests;
        [TestFixture] class Sample {
            string first = "[Fact] public void Ghost() {}";
            string next = @"} class X { [Test] public void Demo() {} }";
            string raw = """} class Y { [Theory] public void Ghost() {} }""";
            [Obsolete] private int rate = rates[Fact];
            [Obsolete] int Current() => rates[Theory];
            void Setup() { int value = rates[Fact]; }
        }
        '''
        self.assertEqual(new_test_owners(source), set())

    def test_known_test_attributes_and_block_or_file_namespaces(self):
        for attribute in ("Fact", "Theory", "Test", "TestCase(5)", "TestCaseSource(nameof(Data))",
                          "TestMethod", "DataTestMethod", "global::Xunit.FactAttribute"):
            with self.subTest(attribute=attribute):
                source = "namespace A . B; public class Fee { [" + attribute + "] public void Works() {} }"
                self.assertEqual(new_test_owners(source), {"A.B.Fee"})

    def test_ambiguous_declarations_do_not_impose_a_file_requirement(self):
        for name in ("abstract class Base", "partial class Cart", "class Cart<T>", "class Outer { class Inner"):
            with self.subTest(name=name):
                source = name + " { [Fact] public void Demo() {} }" + ("}" if "Outer" in name else "")
                self.assertEqual(new_test_owners(source), set())
        self.assertEqual(new_test_owners("#if DEV\nclass Test { [Test] public void Demo() {} }\n#endif"), set())
