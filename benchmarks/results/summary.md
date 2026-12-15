Photos: 1000 from the BOSSbase test half. Run time: 137 minutes.

**Clean photos (false alarms):**

| Photo | Statistical and signature tests | Learned detector | RAT Finder verdict |
|---|---|---|---|
| JPEG, quality 75 | 0.1% | 0.0% | 0.1% |
| photo as it is | 1.0% | 1.7% | 1.0% |
| photo that was a JPEG | 0.3% | 0.0% | 0.3% |

**Photos with hidden data (detection rate):**

| Method | Bits per pixel | Statistical and signature tests | Learned detector | RAT Finder verdict | Learned detector P_E |
|---|---|---|---|---|---|
| Adaptive | 0.05 | 1.0% | 2.0% | 1.0% | 0.466 |
| Adaptive | 0.1 | 1.0% | 2.1% | 1.0% | 0.433 |
| Adaptive | 0.2 | 0.8% | 4.5% | 0.8% | 0.369 |
| Adaptive | 0.4 | 0.9% | 33.6% | 0.9% | 0.204 |
| Adaptive in JPEG | 0.02 | 0.1% | 0.0% | 0.1% |  |
| Adaptive in JPEG | 0.05 | 0.2% | 0.0% | 0.2% |  |
| Adaptive in JPEG | 0.1 | 0.2% | 0.0% | 0.2% |  |
| DCT | 0.02 | 98.5% | 4.6% | 98.5% | 0.431 |
| LSB | 0.05 | 65.0% | 4.0% | 65.0% | 0.341 |
| LSB | 0.1 | 94.5% | 12.5% | 94.5% | 0.241 |
| LSB | 0.2 | 99.1% | 47.8% | 99.1% | 0.153 |
| LSB | 0.4 | 100.0% | 78.4% | 100.0% | 0.084 |
| LSB matching | 0.05 | 3.2% | 4.0% | 3.2% | 0.344 |
| LSB matching | 0.1 | 4.8% | 9.8% | 4.8% | 0.252 |
| LSB matching | 0.2 | 5.8% | 42.3% | 5.8% | 0.154 |
| LSB matching | 0.4 | 6.5% | 80.2% | 6.5% | 0.074 |
| LSB matching, scattered | 0.05 | 2.1% | 5.1% | 2.1% | 0.291 |
| LSB matching, scattered | 0.1 | 2.7% | 21.8% | 2.7% | 0.197 |
| LSB matching, scattered | 0.2 | 5.4% | 52.8% | 5.4% | 0.117 |
| LSB matching, scattered | 0.4 | 6.5% | 81.2% | 6.5% | 0.064 |
| LSB, scattered | 0.05 | 63.9% | 5.3% | 63.9% | 0.295 |
| LSB, scattered | 0.1 | 98.8% | 20.5% | 98.8% | 0.190 |
| LSB, scattered | 0.2 | 99.8% | 55.4% | 99.8% | 0.114 |
| LSB, scattered | 0.4 | 100.0% | 84.7% | 100.0% | 0.064 |
