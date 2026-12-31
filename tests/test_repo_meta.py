import tempfile
import unittest
from pathlib import Path

from tests.helpers import write_tree
from fetchdepth_check.repo_meta import detect_vcs_versioning, summary_line


def detect(files: dict[str, str]):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        write_tree(base, files)
        return detect_vcs_versioning(base)


def tools(items):
    return [(v.tool, v.source) for v in items]


class TestVcsDetection(unittest.TestCase):
    def test_no_files(self):
        self.assertEqual(detect({}), [])

    def test_plain_static_project_is_not_flagged(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"setuptools>=68\"]\nbuild-backend = \"setuptools.build_meta\"\n\n"
                "[project]\nname = \"x\"\nversion = \"1.0.0\"\n"
            )
        }
        self.assertEqual(detect(files), [])
        self.assertEqual(detect({"package.json": '{"name": "x"}'}), [])

    def test_setuptools_scm_table(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"setuptools>=68\", \"setuptools-scm>=8\"]\n\n"
                "[project]\nname = \"x\"\ndynamic = [\"version\"]\n\n[tool.setuptools_scm]\n"
            )
        }
        self.assertEqual(tools(detect(files)), [("setuptools-scm", "pyproject.toml")])

    def test_setuptools_scm_underscore_name(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"setuptools_scm[toml]>=8\"]\n\n"
                "[project]\nname = \"x\"\ndynamic = [\"version\"]\n"
            )
        }
        self.assertEqual(tools(detect(files)), [("setuptools-scm", "pyproject.toml")])

    def test_setuptools_scm_requires_without_dynamic_version_is_ignored(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"setuptools>=68\", \"setuptools-scm>=8\"]\n\n"
                "[project]\nname = \"x\"\nversion = \"1.0.0\"\n"
            )
        }
        self.assertEqual(detect(files), [])

    def test_dynamic_version_without_vcs_backend_is_ignored(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"setuptools>=68\"]\n\n"
                "[project]\nname = \"x\"\ndynamic = [\"version\"]\n\n"
                "[tool.setuptools.dynamic]\nversion = {attr = \"x.__version__\"}\n"
            )
        }
        self.assertEqual(detect(files), [])

    def test_commented_out_table_is_ignored(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"setuptools>=68\"]\n\n"
                "[project]\nname = \"x\"\nversion = \"1.0.0\"\n\n"
                "# [tool.setuptools_scm]\n"
            )
        }
        self.assertEqual(detect(files), [])

    def test_hatch_vcs(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"hatchling\", \"hatch-vcs\"]\nbuild-backend = \"hatchling.build\"\n\n"
                "[project]\nname = \"x\"\ndynamic = [\"version\"]\n\n"
                "[tool.hatch.version]\nsource = \"vcs\"\n\n[tool.hatch.build.targets.wheel]\npackages = [\"src/x\"]\n"
            )
        }
        items = detect(files)
        self.assertEqual(tools(items), [("hatch-vcs", "pyproject.toml")])
        self.assertIn("vcs", items[0].evidence)

    def test_hatch_static_version_is_ignored(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"hatchling\"]\n\n[project]\nname = \"x\"\nversion = \"1.0.0\"\n\n"
                "[tool.hatch.version]\nsource = \"code\"\npath = \"src/x/__about__.py\"\n"
            )
        }
        self.assertEqual(detect(files), [])

    def test_hatch_vcs_from_requires_with_dynamic_version(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\n  \"hatchling\",\n  \"hatch-vcs\",\n]\n\n"
                "[project]\nname = \"x\"\ndynamic = [\n  \"version\",\n]\n"
            )
        }
        self.assertEqual(tools(detect(files)), [("hatch-vcs", "pyproject.toml")])

    def test_pdm_scm(self):
        files = {
            "pyproject.toml": (
                "[project]\nname = \"x\"\ndynamic = [\"version\"]\n\n"
                "[tool.pdm.version]\nsource = \"scm\"\n"
            )
        }
        self.assertEqual(tools(detect(files)), [("pdm-backend (scm)", "pyproject.toml")])

    def test_uv_dynamic_versioning(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"hatchling\", \"uv-dynamic-versioning\"]\n\n"
                "[project]\nname = \"x\"\ndynamic = [\"version\"]\n\n"
                "[tool.uv-dynamic-versioning]\n"
            )
        }
        self.assertEqual(tools(detect(files)), [("uv-dynamic-versioning", "pyproject.toml")])

    def test_setup_py_use_scm_version(self):
        files = {"setup.py": "from setuptools import setup\nsetup(name='x', use_scm_version=True)\n"}
        self.assertEqual(tools(detect(files)), [("setuptools-scm", "setup.py")])

    def test_versioneer_via_pyproject(self):
        files = {"pyproject.toml": "[tool.versioneer]\nVCS = \"git\"\n"}
        self.assertEqual(tools(detect(files)), [("versioneer", "pyproject.toml")])

    def test_versioneer_via_setup_cfg(self):
        files = {"setup.cfg": "[metadata]\nname = x\n\n[versioneer]\nVCS = git\n"}
        self.assertEqual(tools(detect(files)), [("versioneer", "setup.cfg")])

    def test_versioneer_script_at_root(self):
        files = {"versioneer.py": "# versioneer\n", "pkg/_version.py": ""}
        self.assertEqual(tools(detect(files)), [("versioneer", "versioneer.py")])

    def test_multiple_tools_are_all_reported(self):
        files = {
            "pyproject.toml": (
                "[build-system]\nrequires = [\"hatchling\", \"hatch-vcs\"]\n"
                "[project]\nname = \"x\"\ndynamic = [\"version\"]\n"
                "[tool.hatch.version]\nsource = \"vcs\"\n"
            ),
            "setup.cfg": "[versioneer]\nVCS = git\n",
            "versioneer.py": "",
        }
        self.assertEqual(
            tools(detect(files)),
            [("hatch-vcs", "pyproject.toml"), ("versioneer", "setup.cfg"), ("versioneer", "versioneer.py")],
        )

    def test_summary_line(self):
        self.assertEqual(summary_line([]), "no git-derived versioning detected")
        line = summary_line([detect_vcs_versioning_placeholder()])
        self.assertIn("setuptools-scm", line)


def detect_vcs_versioning_placeholder():
    from fetchdepth_check.repo_meta import VcsVersioning

    return VcsVersioning("setuptools-scm", "pyproject.toml", "[tool.setuptools_scm]")


if __name__ == "__main__":
    unittest.main()
