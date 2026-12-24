"""Links between source files read from their text: what is stated on an import line, and what is a name match."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import source_links
from verrun.source_links import neighbourhood, reasons, references, stem_index, weights

A = "a/src/main/java/org/sample/a"
B = "b/src/main/java/org/sample/b"
CODE = [f"{A}/web/InvoiceController.java", f"{A}/service/InvoiceService.java", f"{B}/service/InvoiceService.java",
        f"{A}/store/InvoiceJpaRepository.java", f"{A}/store/InvoiceEntity.java", f"{A}/List.java",
        f"{A}/store/Ledger.java", "py/app/core.py", "py/app/flow.py", "web/src/svc/invoiceService.ts",
        "web/src/ui/page.ts", "kt/src/main/kotlin/org/sample/k/InvoiceRoutes.kt"]
INDEX = stem_index(CODE)
CONTROLLER = """package org.sample.a.web;

import java.util.List;
import org.sample.a.service.InvoiceService;
import org.springframework.stereotype.Service;
// use the InvoiceEntity when needed
public class InvoiceController {
    private final InvoiceService service;
    private InvoiceJpaRepository repository;
    private Ledger ledger;
}
"""


class References(unittest.TestCase):
    def test_import_is_resolved_by_its_package_and_a_bare_name_is_a_mention(self):
        self.assertEqual(references(CODE[0], CONTROLLER, INDEX), {
            f"{A}/service/InvoiceService.java": "import",       # the package leads to module a, not to b
            f"{A}/store/InvoiceEntity.java": "mention",         # named in a comment
            f"{A}/store/InvoiceJpaRepository.java": "mention",  # used without an import
        })

    def test_an_import_from_outside_the_project_is_no_link(self):
        # java.util.List is not the project's own List, and an ordinary word such as Ledger is no mention.
        found = references(CODE[0], CONTROLLER, INDEX)
        self.assertNotIn(f"{A}/List.java", found)
        self.assertNotIn(f"{A}/store/Ledger.java", found)

    def test_a_name_that_two_modules_share_goes_to_the_nearest_or_to_none(self):
        near = references(f"{B}/web/Other.java", "class Other { InvoiceService s; }", INDEX)
        self.assertEqual(near, {f"{B}/service/InvoiceService.java": "mention"})
        self.assertEqual(references("docs/tool/Note.java", "class Note { InvoiceService s; }", INDEX), {})

    def test_python_typescript_and_kotlin_imports(self):
        self.assertEqual(references("py/app/flow.py", "from .core import Blocked\nimport os.path\n", INDEX),
                         {"py/app/core.py": "import"})
        self.assertEqual(references("web/src/ui/page.ts", 'import { run } from "../svc/invoiceService";\n', INDEX),
                         {"web/src/svc/invoiceService.ts": "import"})
        kotlin = "package org.sample.k\n\nimport org.sample.a.service.InvoiceService\n\nclass InvoiceRoutes(val s: InvoiceService)\n"
        self.assertEqual(references(CODE[-1], kotlin, INDEX), {f"{A}/service/InvoiceService.java": "import"})

    def test_a_sentence_that_starts_with_an_import_word_states_nothing(self):
        text = "// use the InvoiceJpaRepository here\n// from now on InvoiceEntity is final\n"
        self.assertEqual(set(references(f"{A}/web/X.java", text, INDEX).values()), {"mention"})

    def test_a_line_is_read_to_a_bound(self):
        # Every name on an import line is looked up in the line again: a generated line of many names cost
        # the square of its length. Names are read from the first LINE_LIMIT characters of a line.
        index = stem_index(["m/a/First.java", "m/a/Last.java"])
        line = "import m.a.First; " + "x" * source_links.LINE_LIMIT + " import m.a.Last;"
        self.assertEqual(references("m/b/Me.java", line, index), {"m/a/First.java": "import"})
        self.assertEqual(references("m/b/Me.java", "import m.a.First;\nimport m.a.Last;", index),
                         {"m/a/First.java": "import", "m/a/Last.java": "import"})

    def test_a_line_that_states_no_project_path_is_no_import(self):
        # Regression: the first place a name stood on the line decided, and that is the bare name. Imports of
        # the standard library and of packages were reported as imports of project files of the same name.
        index = stem_index(["app/logging.py", "app/json.py", "app/orders/refund.py", "src/components/Button.tsx",
                            "src/app/orders/OrderService.ts", "src/legacy/OrderService.ts", "shop/time/Clock.java"])
        self.assertEqual(references("app/orders/refund.py", "import logging\nimport json\n", index), {})
        self.assertEqual(references("src/app/Page.tsx", "import { Button } from '@mui/material';\n", index), {})
        self.assertEqual(references("shop/web/A.java", "import java.time.Clock;\n", index), {})
        # The path the line gives is followed, not the nearest file of that name.
        self.assertEqual(references("src/app/orders/OrderController.ts",
                                    "import { OrderService } from '../../legacy/OrderService';\n", index),
                         {"src/legacy/OrderService.ts": "import"})
        # A package of another project that agrees in part is a name match at most.
        partly = references("shop/web/A.java", "import com.vendor.legacy.OrderService;\n", index)
        self.assertEqual(partly, {"src/legacy/OrderService.ts": "mention"})

    def test_a_call_of_a_function_named_require_is_no_import_line(self):
        # Regression: require(isinstance(check, dict), ...) made every module named like a variable an import.
        index = stem_index(["src/tool/check.py", "src/tool/core.py", "web/lib/check.js", "web/app.js"])
        self.assertEqual(references("src/tool/core.py", "    require(isinstance(check, dict), 'no check')\n", index), {})
        self.assertEqual(references("web/app.js", "const check = require('./lib/check');\n", index),
                         {"web/lib/check.js": "import"})

    def test_names_that_stand_in_every_file_are_no_names(self):
        # Regression: def __init__ linked every class to the __init__.py of its package.
        index = stem_index(["src/pkg/__init__.py", "src/pkg/__main__.py", "src/pkg/refund.py"])
        self.assertEqual(index, {"refund": ["src/pkg/refund.py"]})
        text = 'class Refund:\n    def __init__(self): ...\nif __name__ == "__main__": ...\n'
        self.assertEqual(references("src/pkg/refund.py", text, index), {})
        self.assertFalse(source_links.distinctive("__init__"))

    def test_a_test_beside_its_subject_with_the_same_stem(self):
        # Regression: OrderService.ts and OrderService.test.ts share a stem, and no link to either resolved.
        index = stem_index(["src/orders/OrderService.ts", "src/orders/OrderService.test.ts", "src/web/OrderPage.tsx",
                            "src/cart/order.service.ts", "src/cart/order.component.ts", "src/cart/order.service.spec.ts"])
        line = "import { OrderService } from './OrderService';\n"
        self.assertEqual(references("src/orders/OrderService.test.ts", line, index),
                         {"src/orders/OrderService.ts": "import"})
        self.assertEqual(references("src/web/OrderPage.tsx", "import { OrderService } from '../orders/OrderService';\n",
                                    index), {"src/orders/OrderService.ts": "import"})
        self.assertEqual(references("src/cart/order.service.spec.ts", "import { X } from './order.service';\n", index),
                         {"src/cart/order.service.ts": "import"})

    def test_names_in_other_alphabets_and_a_digit_before_a_name(self):
        # Regression: a name was ASCII only, so SøknadService had no links at all.
        index = stem_index(["src/main/kotlin/no/sample/søknad/SøknadService.kt", "src/main/kotlin/no/sample/web/Api.kt",
                            "src/n/Aa.py", "src/n/Ab.py"])
        self.assertEqual(references("src/main/kotlin/no/sample/web/Api.kt",
                                    "import no.sample.søknad.SøknadService\n", index),
                         {"src/main/kotlin/no/sample/søknad/SøknadService.kt": "import"})
        self.assertEqual(references("src/zz/notes.py", "import 1Aa.1Ab\n", index), {})

    def test_a_file_never_links_to_itself(self):
        self.assertEqual(references(CODE[1], "public class InvoiceService { InvoiceService self; }", INDEX), {})


class Neighbourhood(unittest.TestCase):
    TEXTS = {
        "m/store/ParcelJpaRepository.java": "import m.store.ParcelEntity;\ninterface ParcelJpaRepository {}\n",
        "m/store/ParcelEntity.java": "class ParcelEntity {}\n",
        "m/service/ParcelService.java": "import m.store.ParcelJpaRepository;\nclass ParcelService {}\n",
        "m/web/ParcelDesk.java": "import m.service.ParcelService;\nclass ParcelDesk {}\n",
        "m/web/ParcelDeskTest.java": "import m.web.ParcelDesk;\nclass ParcelDeskTest {}\n",
        "m/other/Unrelated.java": "class Unrelated {}\n",
    }

    def run_from(self, core, searching=True, **bounds):
        index, opened, asked = stem_index(self.TEXTS), [], []

        def read(path):
            opened.append(path)
            return self.TEXTS.get(path)

        def named(names):
            asked.append(names)
            if not searching:
                return None
            return {path for path, text in self.TEXTS.items() if any(name in text for name in names)}

        edges, first = neighbourhood(core, index, read, named, lambda path: path,
                                     lambda path: not path.endswith("Test.java"), **bounds)
        return edges, first, opened, asked

    def test_two_steps_reach_the_file_that_names_the_service_and_not_the_repository(self):
        core = ["m/store/ParcelJpaRepository.java"]
        edges, first, opened, asked = self.run_from(core)
        self.assertEqual(edges["m/service/ParcelService.java", core[0]], "import")
        self.assertEqual(edges["m/web/ParcelDesk.java", "m/service/ParcelService.java"], "import")
        self.assertIn("m/service/ParcelService.java", first)
        self.assertEqual(len(asked), 2)
        self.assertNotIn("m/other/Unrelated.java", opened)
        # The test of the desk is three links from the repository: outside the bounded neighbourhood.
        self.assertNotIn("m/web/ParcelDeskTest.java", {source for source, _ in edges})
        weight = weights(edges, core, first)
        self.assertGreater(weight["m/service/ParcelService.java"], weight["m/web/ParcelDesk.java"])
        self.assertEqual(reasons("m/web/ParcelDesk.java", edges, [*core, *first]), "imports ParcelService")
        self.assertEqual(reasons("m/store/ParcelEntity.java", edges, [*core, *first]), "imported by ParcelJpaRepository")

    def test_without_a_search_only_stated_imports_of_the_followed_files_are_known(self):
        core = ["m/service/ParcelService.java"]
        edges, first, opened, _ = self.run_from(core, searching=False)
        self.assertEqual(set(edges), {(core[0], "m/store/ParcelJpaRepository.java"),
                                      ("m/store/ParcelJpaRepository.java", "m/store/ParcelEntity.java")})
        self.assertEqual(first, ["m/store/ParcelJpaRepository.java"])

    def test_the_importers_of_a_class_with_an_ordinary_word_for_a_name_are_searched_for(self):
        # Regression: only names of mixed case were searched for, so nothing led from Voucher to its users.
        texts = {"m/model/Voucher.java": "class Voucher {}\n",
                 "m/billing/LedgerService.java": "import m.model.Voucher;\nclass LedgerService {}\n",
                 "m/notes/Remark.java": "// a voucher, or Voucher, is mentioned here\nclass Remark {}\n"}
        with patch.dict(self.TEXTS, texts, clear=True):
            edges, _, _, asked = self.run_from(["m/model/Voucher.java"])
        self.assertIn(["Voucher"], asked)
        self.assertEqual(edges.get(("m/billing/LedgerService.java", "m/model/Voucher.java")), "import")
        # An ordinary word in a comment is no link.
        self.assertNotIn(("m/notes/Remark.java", "m/model/Voucher.java"), edges)

    def test_reading_is_bounded_by_the_arguments(self):
        many = {f"m/use/User{number:03}.java": "import m.store.ParcelEntity;\n" for number in range(200)}
        with patch.dict(self.TEXTS, many):
            _, _, opened, _ = self.run_from(["m/store/ParcelEntity.java"], referrers=5, ring=2)
        self.assertLessEqual(len(opened), 1 + 2 + 2 * 5)

    def test_the_reading_is_the_same_from_a_hundred_files_to_a_hundred_thousand(self):
        # Every extra file imports the entity and names the service: all of them are found by both searches.
        core, counts = ["m/store/ParcelEntity.java", "m/service/ParcelService.java"], {}
        for size in (100, 1_000, 10_000, 100_000):
            many = {f"m/use{number % 50:02}/User{number:06}.java": "import m.store.ParcelEntity;\nParcelService s;\n"
                    for number in range(size)}
            with patch.dict(self.TEXTS, many):
                edges, first, opened, asked = self.run_from(core)
            counts[size] = (len(opened), len(asked), len(first), len(edges))
            self.assertLessEqual(len(opened), len(core) + source_links.RING + 2 * source_links.REFERRERS)
            self.assertLessEqual(len(asked), 2)
        self.assertEqual(len(set(counts.values())), 1, counts)

    def test_the_second_step_is_taken_from_no_more_files_than_the_ring(self):
        # A file that imports many project classes: without the bound every one of them would be read.
        many = {f"m/part/Part{number:03}.java": f"class Part{number:03} {{}}\n" for number in range(60)}
        many["m/hub/ParcelHub.java"] = "".join(f"import m.part.Part{number:03};\n" for number in range(60))
        with patch.dict(self.TEXTS, many):
            edges, first, opened, _ = self.run_from(["m/hub/ParcelHub.java"], referrers=3, ring=4)
        self.assertEqual(len([edge for edge in edges if edge[0] == "m/hub/ParcelHub.java"]), 60)
        self.assertEqual(len(first), 4)
        self.assertLessEqual(len(opened), 1 + 4 + 2 * 3)


if __name__ == "__main__":
    unittest.main()
