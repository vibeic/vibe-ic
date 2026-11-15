"""Real-file native Liberty inputs for consumer tests in the EDA image."""
from libparse import LibertyParser

import vibeic_temp


def library(text):
    with vibeic_temp.TemporaryFile(mode="w+") as stream:
        stream.write(text)
        stream.seek(0)
        return LibertyParser(stream).ast
