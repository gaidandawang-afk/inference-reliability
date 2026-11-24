"""Build pinned vLLM sources for Hopper. Run on the target Linux Docker host."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
from urllib.request import urlopen

BEFORE = "7bd82002ae0e7ee8c4e5da0d43cfe0fd85372b4a"
AFTER = "3f8d42c81fe8d3842a9e05c9f5d98290b7f79736"
CUTLASS = "7d49e6c7e2f8896c47f586706e67e1fb215529dc"
CUTLASS_SHA256 = "851966176ee88d71e060ba7d11c2f5ecbe826d169dadb20303078b12b21e7195"


def unpack(data, dest, *, strip_root=False):
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            if strip_root:
                parts = Path(member.name).parts[1:]
                if not parts:
                    continue
                member.name = str(Path(*parts))
            candidate = (dest / member.name).resolve()
            if not candidate.is_relative_to(dest.resolve()) or member.issym() or member.islnk():
                raise ValueError(f"unexpected source archive member {member.name}")
            archive.extract(member, dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vllm-repo", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--cutlass-archive", type=Path, help="optional archive of the pinned CUTLASS commit")
    parser.add_argument("--image", default="reliability/vllm-6587:pp2")
    args = parser.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=False)
    manifest = {"before": BEFORE, "after": AFTER, "cutlass": CUTLASS, "sources": {}}
    for name, commit in (("before", BEFORE), ("after", AFTER)):
        data = subprocess.check_output(["git", "-C", str(args.vllm_repo), "archive", commit])
        manifest["sources"][name] = hashlib.sha256(data).hexdigest()
        unpack(data, args.work_dir / name)
    # Use the vendored CUTLASS instead of letting CMake fetch it at build time.
    cmake = args.work_dir / "before/CMakeLists.txt"
    original = cmake.read_bytes()
    marker = b"  FetchContent_MakeAvailable(cutlass)"
    if original.count(marker) != 1:
        raise ValueError("missing or ambiguous CUTLASS build directive")
    cmake.write_bytes(original.replace(marker, b"  set(FETCHCONTENT_SOURCE_DIR_CUTLASS /opt/cutlass)\n" + marker))
    cutlass = (args.cutlass_archive.read_bytes() if args.cutlass_archive else
               urlopen(f"https://codeload.github.com/NVIDIA/cutlass/tar.gz/{CUTLASS}", timeout=600).read())
    manifest["sources"]["cutlass"] = hashlib.sha256(cutlass).hexdigest()
    if manifest["sources"]["cutlass"] != CUTLASS_SHA256:
        raise ValueError("CUTLASS archive does not match the pinned input")
    unpack(cutlass, args.work_dir / "cutlass", strip_root=True)
    shutil.copyfile(Path(__file__).with_name("Dockerfile"), args.work_dir / "Dockerfile")
    subprocess.run(["docker", "build", "-t", args.image, str(args.work_dir)], check=True)
    info = json.loads(subprocess.check_output(["docker", "image", "inspect", args.image]))[0]
    manifest["image_id"] = info["Id"]
    (args.work_dir / "build.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
