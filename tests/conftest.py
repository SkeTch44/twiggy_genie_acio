import os
import tempfile
from pathlib import Path

# Never run the local suite against a configured production database.
_test_dir = tempfile.TemporaryDirectory()
os.environ['DATABASE_URL'] = 'sqlite:///' + str(Path(_test_dir.name) / 'test.db')
