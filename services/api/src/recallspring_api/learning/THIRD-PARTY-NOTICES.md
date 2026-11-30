# Third-party notices: FSRS

The schedules in this folder use **py-fsrs** (FSRS-6), by Open Spaced Repetition:
https://github.com/open-spaced-repetition/py-fsrs

- `facts.py`: the review schedule of facts (`rs-facts-fsrs6-v1`, ADR-015);
- `fsrs_shadow.py`: FSRS-6 computed beside the concept ladder, for comparison only (ADR-014).

py-fsrs is a dependency (`services/api/requirements.in`, pinned in `requirements.lock`), not copied into this
repository; RecallSpring calls its `Scheduler`, `Card`, `Rating` and `State`. Its licence:

```
MIT License

Copyright (c) 2022 Open Spaced Repetition

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
