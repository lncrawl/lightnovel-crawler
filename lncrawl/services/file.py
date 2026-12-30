import logging
import os
from pathlib import Path
import shutil

from ..context import ctx
from ..exceptions import ServerErrors
from ..utils.folder_worker import remove_folders, run_apart
from ..utils.text_tools import is_compressed, text_compress, text_decompress

logger = logging.getLogger(__name__)

StrPath = str | Path


class FileService:
    def __init__(self) -> None:
        pass

    @property
    def root(self):
        return ctx.config.app.app_dir

    def resolve(self, file: StrPath) -> Path:
        if isinstance(file, str):
            file = Path(file.lstrip("/"))
        if file.is_absolute():
            return file
        return self.root / file

    def exists(self, file_path: StrPath):
        return self.resolve(file_path).is_file()

    def load(self, file_path: StrPath) -> bytes:
        file = self.resolve(file_path)
        if not file.is_file():
            raise ServerErrors.no_such_file
        return file.read_bytes()

    def save(self, file_path: StrPath, content: bytes) -> Path:
        file = self.resolve(file_path)
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(f"{file.suffix}.tmp")
        try:
            tmp.write_bytes(content)
            os.replace(tmp, file)
        finally:
            tmp.unlink(missing_ok=True)
        return file

    def load_text(
        self,
        file_path: StrPath,
        encoding: str = "utf-8",
    ) -> str:
        data = self.load(file_path)
        if is_compressed(data):
            data = text_decompress(data)
        return data.decode(encoding)

    def save_text(
        self,
        file_path: StrPath,
        content: str,
        compress: bool = True,
        encoding: str = "utf-8",
    ) -> Path:
        data = content.encode(encoding)
        if compress or is_compressed(data):
            data = text_compress(data)
        return self.save(file_path, data)

    def remove_folders(self, *folders: Path) -> None:
        """Delete folders with everything in them, as far as possible."""
        found = [str(folder) for folder in folders if folder.exists()]
        if not found:
            return
        try:
            for _ in run_apart(remove_folders, found):
                pass
        except Exception:
            logger.warning("Could not delete the folders in a process of its own", exc_info=True)
        # Does nothing for a folder that is gone
        for folder in found:
            shutil.rmtree(folder, ignore_errors=True)

    def utime(self, file: StrPath) -> None:
        path = self.resolve(file)
        if path.exists():
            os.utime(path)
