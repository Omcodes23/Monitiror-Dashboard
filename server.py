from flask import Flask, request, jsonify, render_template
import json
import time
import threading
import os
from datetime import datetime

# Completely disable all logging
import logging
logging.disable(logging.CRITICAL)  # Disable all logging at the root

# Also disable Flask's werkzeug logger
log = logging.getLogger('werkzeug')
log.disabled = True

app = Flask(__name__)

# Disable Flask's default logging
app.logger.disabled = True

# In-memory data store
machines_data = {}
machine_intervals = {}  # Store intervals separately for easy access
device_names = {}  # Store custom device names
data_lock = threading.Lock()

# Configuration and data storage
CONFIG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
CONFIG_FILE = os.path.join(CONFIG_DIR, 'montiror_config.json')
BACKUP_DIR = os.path.join(CONFIG_DIR, 'backups')

# Set refresh interval to 5 seconds (real-time)
DEFAULT_REFRESH_INTERVAL = 5

# Ensure directories exist
os.makedirs(CONFIG_DIR, exist_ok=True)
os.makedirs(BACKUP_DIR, exist_ok=True)

def initialize_config():
    """Initialize configuration file if it doesn't exist"""
    if not os.path.exists(CONFIG_FILE):
        default_config = {
            "device_names": {},
            "machine_intervals": {},
            "last_update": time.time()
        }
        try:
            with open(CONFIG_FILE, 'w') as f:
                json.dump(default_config, f, indent=2)
            print(f"Initialized config file at {CONFIG_FILE}")
        except Exception as e:
            print(f"Error initializing config file: {e}")

def save_config():
    """Save current configuration and data to disk"""
    try:
        # Create a copy of the data we need to save while holding the lock
        with data_lock:
            config_data = {
                "device_names": device_names.copy(),
                "machine_intervals": machine_intervals.copy(),
                "last_update": time.time()
            }
        
        # Then perform file operations without holding the lock
        temp_file = CONFIG_FILE + '.tmp'
        with open(temp_file, 'w') as f:
            json.dump(config_data, f, indent=2)
        # Then rename it to the actual file (atomic operation)
        os.replace(temp_file, CONFIG_FILE)
        print(f"Saved config to {CONFIG_FILE}")
    except Exception as e:
        print(f"Error saving config: {e}")
        # Re-raise the exception so callers can handle it
        raise

def load_config():
    """Load configuration from disk"""
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, 'r') as f:
                config_data = json.load(f)
                with data_lock:
                    device_names.clear()  # Clear existing data
                    machine_intervals.clear()
                    device_names.update(config_data.get("device_names", {}))
                    machine_intervals.update(config_data.get("machine_intervals", {}))
            print(f"Loaded config from {CONFIG_FILE}")
        else:
            print("Config file not found, initializing...")
            initialize_config()
    except json.JSONDecodeError:
        print("Config file is corrupted, reinitializing...")
        initialize_config()
    except Exception as e:
        print(f"Error loading config: {e}")
        initialize_config()

@app.route('/')
def index():
    """Serve the main dashboard page"""
    # Always use the fixed 5-second refresh interval
    return render_template('index.html', refresh_interval=DEFAULT_REFRESH_INTERVAL)

@app.route('/api/rename_device', methods=['POST'])
def rename_device():
    """Endpoint to rename a device"""
    if not request.json or 'machine_id' not in request.json or 'new_name' not in request.json:
        return jsonify({"error": "Missing machine_id or new_name"}), 400
    
    machine_id = request.json['machine_id']
    new_name = request.json['new_name'].strip()
    
    if not new_name:
        return jsonify({"error": "Device name cannot be empty"}), 400
    
    try:
        print(f"Renaming device {machine_id} to {new_name}")
        
        # First update the device name (inside lock)
        with data_lock:
            device_names[machine_id] = new_name
        
        print(f"Updated device name in memory, now saving config...")
        
        # Then save config (separate operation)
        try:
            # Create a copy of the data we need to save
            with data_lock:
                config_data = {
                    "device_names": device_names.copy(),
                    "machine_intervals": machine_intervals.copy(),
                    "last_update": time.time()
                }
                
            # Save configuration without holding the lock
            temp_file = CONFIG_FILE + '.tmp'
            with open(temp_file, 'w') as f:
                json.dump(config_data, f, indent=2)
            os.replace(temp_file, CONFIG_FILE)
            print(f"Successfully saved config after renaming {machine_id}")
        except Exception as save_error:
            print(f"Error saving config during rename: {save_error}")
            # Continue processing even if save fails
        
        print(f"Preparing response for rename of {machine_id}")
        
        # Return success response with updated data
        with data_lock:
            response_data = {
                "status": "success",
                "new_name": new_name,
                "machine_id": machine_id,
                "timestamp": time.time(),
                "device_names": device_names.copy()  # Send a copy of device names
            }
        
        print(f"Sending rename response for {machine_id}")
        return jsonify(response_data), 200
    except Exception as e:
        print(f"Error renaming device: {e}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/report', methods=['POST'])
def report():
    """Endpoint for agents to report data"""
    if not request.json:
        return jsonify({"error": "Invalid data format"}), 400
    
    try:
        data = request.json
        machine_id = data.get('system', {}).get('machine_id')
        
        if not machine_id:
            return jsonify({"error": "Missing machine ID"}), 400
        
        # Get the interval from the data
        interval = data.get('interval', DEFAULT_REFRESH_INTERVAL)
        
        # Store the data and interval
        with data_lock:
            if machine_id not in machines_data:
                machines_data[machine_id] = []
            machines_data[machine_id].append(data)
            
            # Store the interval separately for quick access
            machine_intervals[machine_id] = interval
            
            # Limit to last 1000 entries per machine
            if len(machines_data[machine_id]) > 1000:
                machines_data[machine_id] = machines_data[machine_id][-1000:]
        
        # Save data to disk occasionally (no logging)
        if data.get('timestamp', 0) % 60 < 10:  # Save roughly every minute
            save_data_to_disk()
            
        return jsonify({
            "status": "success",
            "interval": interval  # Return the interval back to confirm
        }), 200
    
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/machines', methods=['GET'])
def get_machines():
    """Return list of reporting machines"""
    try:
        # Add cache control headers to prevent caching
        response = jsonify(get_machines_data())
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        return response
    except Exception as e:
        print(f"Error getting machines: {e}")
        return jsonify({"error": str(e)}), 500

def get_machines_data():
    """Get machine data with thread safety"""
    with data_lock:
        machine_list = []
        current_time = time.time()
        for machine_id, data_points in machines_data.items():
            if data_points:
                latest = data_points[-1]
                last_seen = latest.get('timestamp', 0)
                
                # Use custom device name if available, otherwise use hostname
                display_name = device_names.get(machine_id, latest.get('system', {}).get('hostname', 'Unknown'))
                
                machine_list.append({
                    "machine_id": machine_id,
                    "hostname": latest.get('system', {}).get('hostname', 'Unknown'),
                    "display_name": display_name,
                    "platform": latest.get('system', {}).get('platform', 'Unknown'),
                    "last_seen": last_seen,
                    "interval": machine_intervals.get(machine_id, DEFAULT_REFRESH_INTERVAL),
                    "status": "online" if (current_time - last_seen) < 60 else "offline"
                })
        
        # Sort by status (online first) then by display name
        machine_list.sort(key=lambda x: (x["status"] != "online", x["display_name"]))
        return machine_list

@app.route('/api/machine/<machine_id>', methods=['GET'])
def get_machine_data(machine_id):
    """Return data for a specific machine"""
    with data_lock:
        if machine_id not in machines_data or not machines_data[machine_id]:
            return jsonify({"error": "Machine not found"}), 404
        
        # Get the latest data point
        latest_data = machines_data[machine_id][-1]
        
        # Always use fixed interval
        latest_data['interval'] = DEFAULT_REFRESH_INTERVAL
        
        # Return the data with cache control headers
        response = jsonify(latest_data)
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        return response

def save_data_to_disk():
    """Periodically save data to disk as backup"""
    try:
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        with data_lock:
            # Save all data including device names
            save_data = {
                "machines_data": machines_data,
                "machine_intervals": machine_intervals,
                "device_names": device_names,
                "timestamp": timestamp
            }
            backup_file = os.path.join(BACKUP_DIR, f'backup_{timestamp}.json')
            with open(backup_file, 'w') as f:
                json.dump(save_data, f, indent=2)
            
            # Clean up old backup files - keep only the 5 most recent
            backup_files = sorted([f for f in os.listdir(BACKUP_DIR) if f.startswith('backup_')])
            for old_file in backup_files[:-5]:
                try:
                    os.remove(os.path.join(BACKUP_DIR, old_file))
                except:
                    pass
    except Exception as e:
        print(f"Error saving backup: {e}")

def load_data_from_disk():
    """Load the most recent backup on startup"""
    try:
        backup_files = sorted([f for f in os.listdir(BACKUP_DIR) if f.startswith('backup_')])
        if backup_files:
            latest_backup = backup_files[-1]
            with open(os.path.join(BACKUP_DIR, latest_backup), 'r') as f:
                saved_data = json.load(f)
                
                # Load all data including device names
                global machines_data, machine_intervals, device_names
                machines_data = saved_data.get("machines_data", {})
                machine_intervals = saved_data.get("machine_intervals", {})
                device_names = saved_data.get("device_names", {})
    except Exception as e:
        print(f"Error loading backup: {e}")

def cleanup_old_data():
    """Remove data from machines that haven't reported in a long time"""
    try:
        current_time = time.time()
        with data_lock:
            # Identify machines that haven't reported in 7 days
            inactive_machines = []
            for machine_id, data_points in machines_data.items():
                if not data_points:
                    inactive_machines.append(machine_id)
                    continue
                    
                last_seen = data_points[-1].get('timestamp', 0)
                if (current_time - last_seen) > (7 * 24 * 3600):  # 7 days in seconds
                    inactive_machines.append(machine_id)
            
            # Remove inactive machines
            for machine_id in inactive_machines:
                if machine_id in machines_data:
                    del machines_data[machine_id]
                if machine_id in machine_intervals:
                    del machine_intervals[machine_id]
                # Don't remove from device_names to preserve custom names
                
            print(f"Cleaned up {len(inactive_machines)} inactive machines")
    except Exception as e:
        print(f"Error during cleanup: {e}")

def maintenance_thread():
    """Background thread for maintenance tasks"""
    while True:
        try:
            cleanup_old_data()
            time.sleep(3600)  # Run maintenance hourly
        except Exception:
            time.sleep(60)  # On error, retry after a minute

@app.route('/api/delete_machine', methods=['POST'])
def delete_machine():
    """Endpoint to delete a machine"""
    if not request.json or 'machine_id' not in request.json:
        return jsonify({"error": "Missing machine_id"}), 400
    
    machine_id = request.json['machine_id']
    
    try:
        with data_lock:
            # Remove machine data
            if machine_id in machines_data:
                del machines_data[machine_id]
            if machine_id in machine_intervals:
                del machine_intervals[machine_id]
            # Optionally remove from device_names
            if machine_id in device_names:
                del device_names[machine_id]
        
        print(f"Deleted machine {machine_id}")
        return jsonify({"status": "success", "machine_id": machine_id}), 200
    except Exception as e:
        print(f"Error deleting machine: {e}")
        return jsonify({"error": str(e)}), 500

if __name__ == '__main__':
    # Initialize and load configuration
    initialize_config()
    load_config()
    
    # Load any existing data
    load_data_from_disk()
    
    # Start maintenance thread
    threading.Thread(target=maintenance_thread, daemon=True).start()
    
    print("Server started with configuration:")
    print(f"Config file: {CONFIG_FILE}")
    print(f"Backup directory: {BACKUP_DIR}")
    print(f"Current device names: {device_names}")
    
    # Start the server
    app.run(host='0.0.0.0', port=5000, debug=False)
