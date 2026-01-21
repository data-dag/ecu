#!/bin/bash
./obdlink_connect.sh
source obd-env/bin/activate
python obd_logger.py

