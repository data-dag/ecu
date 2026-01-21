import obd
import csv
import time
from datetime import datetime

# Auto-connect to OBDLink LX (USB or Bluetooth)
connection = obd.OBD("/dev/rfcomm0", baudrate=38400, fast=False, timeout=30)


if connection.status() != obd.OBDStatus.CAR_CONNECTED:
    print("Failed to connect to OBDLink LX. Check Bluetooth/USB pairing and port.")
    exit(1)

# Useful standard PIDs for most vehicles (engine running for full support)
useful_pids = [
    obd.commands.RPM,           # Engine RPM
    obd.commands.SPEED,         # Vehicle speed (km/h)
    obd.commands.COOLANT_TEMP,  # Engine coolant temp
    obd.commands.THROTTLE_POS,   # Throttle position %
    obd.commands.INTAKE_TEMP,   # Intake air temp
    obd.commands.MAF,           # Mass air flow g/s
    obd.commands.SHORT_FUEL_TRIM_1,  # ← underscores only
    obd.commands.LONG_FUEL_TRIM_1, 
    obd.commands.ENGINE_LOAD,   # Engine load %
]

print("Connected! Logging useful PIDs to obd_data.csv (Ctrl+C to stop)...")

# CSV setup with timestamp
with open('obd_data.csv', 'w', newline='') as csvfile:
    writer = csv.writer(csvfile)
    # Header row
    header = ['timestamp'] + [cmd.name for cmd in useful_pids]
    writer.writerow(header)
    
    try:
        while True:
            row = [datetime.now().isoformat()]  # Timestamp
            
            # Query each PID
            for cmd in useful_pids:
                response = connection.query(cmd)
                value = response.value.magnitude if response.value is not None else 'N/A'
                row.append(value)
            
            writer.writerow(row)
            csvfile.flush()  # Save immediately
            print(f"Logged: {row[1]} RPM, {row[2]} km/h, ...")  # Live preview
            
            time.sleep(0.5)  # 2 Hz sampling (adjust as needed)
            
    except KeyboardInterrupt:
        print("\nLogging stopped. Data saved to obd_data.csv")
        connection.close()

