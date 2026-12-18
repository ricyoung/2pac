#!/usr/bin/env python3
"""
2PAC: The Picture Analyzer & Corruption killer
Author: Richard Young
License: 2PAC OpenRAIL-S (see LICENSE)

In memory of Jeff Young, who loved Tupac's music and lived by his values of helping others.
Like Tupac, Jeff believed in bringing people together and always lending a hand to those in need.
May your photos always be as clear as the memories they capture, and may we all strive to help others as Jeff did.
"""

import sys

from find_bad_images import *  # noqa: F401,F403
from find_bad_images import main

if __name__ == "__main__":
    sys.exit(main())
