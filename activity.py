"""Worker progress snapshots. The GUI samples them without queuing per-block signals."""
from threading import Lock


class Activity:
    def __init__(self):
        self.lock = Lock()
        self.data = {}

    def snapshot(self):
        with self.lock:
            return self.data.copy()

    def phase(self, title, total=0, completed=0, unit='files', skipped=0):
        with self.lock:
            self.data = dict(title=title, total=total, completed=completed, unit=unit,
                             skipped=skipped, name='', detail='', size=0, position=0)

    def item(self, name, detail='', size=0):
        with self.lock:
            self.data.update(name=str(name), detail=detail, size=size, position=0)

    def transferred(self, position):
        with self.lock:
            self.data['position'] = position

    def advance(self, skipped=False, amount=1):
        with self.lock:
            self.data['completed'] += amount
            self.data['skipped'] += int(skipped)
            self.data.update(size=0, position=0, detail='', name='')

    def clear(self):
        with self.lock:
            self.data = {}


class TransferWriter:
    """Report bytes written by shutil.copyfileobj without changing its copy semantics."""
    def __init__(self, output, activity):
        self.output = output
        self.activity = activity

    def write(self, data):
        count = self.output.write(data)
        self.activity.transferred(self.output.tell())
        return count
