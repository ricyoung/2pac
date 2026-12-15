Photos: 1000 from the BOSSbase test half. Run time: 80 minutes.

**Clean photos (false alarms):**

| Photo | Statistical and signature tests | Learned detector | RAT Finder verdict |
|---|---|---|---|
| JPEG, quality 75 | 0.1% | 0.0% | 0.1% |
| photo as it is | 1.0% | 3.0% | 1.0% |
| photo that was a JPEG | 0.3% | 0.0% | 0.3% |

**Photos with hidden data (detection rate):**

| Method | Bits per pixel | Statistical and signature tests | Learned detector | RAT Finder verdict | Learned detector P_E |
|---|---|---|---|---|---|
| Adaptive | 0.05 | 1.0% | 2.9% | 1.0% | 0.466 |
| Adaptive | 0.1 | 1.1% | 3.4% | 1.1% | 0.431 |
| Adaptive | 0.2 | 1.1% | 8.0% | 1.1% | 0.361 |
| Adaptive | 0.4 | 1.0% | 38.4% | 1.0% | 0.210 |
| Adaptive in JPEG | 0.02 | 0.2% | 0.0% | 0.2% |  |
| Adaptive in JPEG | 0.05 | 0.1% | 0.0% | 0.1% |  |
| Adaptive in JPEG | 0.1 | 0.1% | 0.0% | 0.1% |  |
| DCT | 0.02 | 98.5% | 6.9% | 98.5% | 0.428 |
| LSB | 0.05 | 64.7% | 5.9% | 64.7% | 0.340 |
| LSB | 0.1 | 94.6% | 18.5% | 94.6% | 0.251 |
| LSB | 0.2 | 99.1% | 56.1% | 99.1% | 0.157 |
| LSB | 0.4 | 100.0% | 82.6% | 100.0% | 0.087 |
| LSB matching | 0.05 | 3.0% | 6.6% | 3.0% | 0.336 |
| LSB matching | 0.1 | 5.1% | 17.3% | 5.1% | 0.251 |
| LSB matching | 0.2 | 5.8% | 54.1% | 5.8% | 0.146 |
| LSB matching | 0.4 | 6.5% | 85.0% | 6.5% | 0.076 |
| LSB matching, scattered | 0.05 | 2.0% | 9.0% | 2.0% | 0.299 |
| LSB matching, scattered | 0.1 | 3.1% | 30.1% | 3.1% | 0.201 |
| LSB matching, scattered | 0.2 | 5.0% | 63.0% | 5.0% | 0.116 |
| LSB matching, scattered | 0.4 | 5.9% | 89.2% | 5.9% | 0.058 |
| LSB, scattered | 0.05 | 63.1% | 9.2% | 63.1% | 0.297 |
| LSB, scattered | 0.1 | 98.7% | 29.5% | 98.7% | 0.198 |
| LSB, scattered | 0.2 | 99.8% | 65.1% | 99.8% | 0.112 |
| LSB, scattered | 0.4 | 100.0% | 88.0% | 100.0% | 0.063 |
