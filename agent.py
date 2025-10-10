import psutil
import requests
import socket
import time
import json
import platform
import uuid
import argparse
import tkinter as tk
from tkinter import messagebox
import os
import sys
import winreg
from pathlib import Path
import threading

# Completely disable logging
import logging
logging.disable(logging.CRITICAL)

# Default configuration 
DEFAULT_SERVER_URL = "https://h9leoxmk5mwf.share.zrok.io/api/report"
# DEFAULT_SERVER_URL = "http://localhost:5000/api/report"
CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".montiror_config.json")
REPORT_INTERVAL = 5  # 5 second refresh by default

def save_config(server_url):
    """Save configuration to file"""
    config = {
        "server_url": server_url
    }
    with open(CONFIG_FILE, 'w') as f:
        json.dump(config, f)

def load_config():
    """Load configuration from file"""
    return {"server_url": DEFAULT_SERVER_URL}

def test_server_connection(server_url, callback):
    """Test server connection in a separate thread"""
    try:
        # Test the connection with a minimal POST request
        test_data = {
            "system": {"hostname": "test", "machine_id": "test"},
            "processes": [],
            "timestamp": time.time(),
            "interval": REPORT_INTERVAL
        }
        response = requests.post(server_url, json=test_data, timeout=5)
        if response.status_code == 200:
            callback(True, None)
        else:
            callback(False, f"Server returned status code: {response.status_code}")
    except requests.exceptions.ConnectionError:
        callback(False, "Could not connect to server. Please check if the server is running and the URL is correct.")
    except Exception as e:
        callback(False, f"Connection error: {str(e)}")

def show_config_window():
    """Show configuration window and return server URL"""
    config = load_config()
    result = {"server_url": None, "success": False}
    
    root = tk.Tk()
    root.title("Montiror Agent Configuration")
    root.geometry("400x180")
    
    # Center the window
    root.eval('tk::PlaceWindow . center')
    
    # Make window stay on top
    root.attributes('-topmost', True)
    
    # Add padding
    frame = tk.Frame(root, padx=20, pady=20)
    frame.pack(expand=True, fill='both')
    
    # Server URL label and entry
    tk.Label(frame, text="Server URL:").pack(anchor='w')
    server_url_var = tk.StringVar(value=config["server_url"])
    server_url_entry = tk.Entry(frame, textvariable=server_url_var, width=50)
    server_url_entry.pack(pady=(0, 10))
    
    # Status label
    status_var = tk.StringVar(value="")
    status_label = tk.Label(frame, textvariable=status_var, fg="blue")
    status_label.pack(pady=(0, 10))
    
    def on_connection_result(success, error_msg):
        if success:
            server_url = server_url_var.get().strip()
            save_config(server_url)
            result["server_url"] = server_url
            result["success"] = True
            root.quit()
        else:
            status_var.set("Connection failed")
            messagebox.showerror("Error", error_msg)
            save_button.config(state='normal')
    
    def on_save():
        server_url = server_url_var.get().strip()
        if not server_url:
            messagebox.showerror("Error", "Server URL cannot be empty")
            return
        
        # Disable save button and show status
        save_button.config(state='disabled')
        status_var.set("Testing connection...")
        root.update()
        
        # Test connection in a separate thread
        threading.Thread(
            target=test_server_connection,
            args=(server_url, on_connection_result),
            daemon=True
        ).start()
    
    # Save button
    save_button = tk.Button(frame, text="Save & Connect", command=on_save)
    save_button.pack(pady=10)
    
    # Handle window close
    def on_closing():
        if messagebox.askokcancel("Quit", "Do you want to quit?"):
            root.quit()
    
    root.protocol("WM_DELETE_WINDOW", on_closing)
    root.mainloop()
    
    return result["server_url"] if result["success"] else None

def add_to_startup():
    """Add the executable to Windows startup"""
    try:
        # Get the path of the current executable
        if getattr(sys, 'frozen', False):
            exe_path = sys.executable
        else:
            exe_path = os.path.abspath(__file__)
        
        # Create the registry key
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, 
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE)
        
        # Add the executable to startup
        winreg.SetValueEx(key, "MontirorAgent", 0, winreg.REG_SZ, exe_path)
        winreg.CloseKey(key)
        return True
    except Exception as e:
        print(f"Error adding to startup: {e}")
        return False

def get_machine_id():
    """Generate a unique ID for this machine"""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, socket.gethostname()))

def collect_process_info():
    """Collect information about running processes"""
    processes = []
    # First, give processes a moment to record their CPU usage
    psutil.cpu_percent(interval=0.1)
    
    # Get CPU count for normalizing process CPU percentages
    cpu_count = psutil.cpu_count()
    
    for proc in psutil.process_iter(['pid', 'name', 'username', 'memory_percent']):
        try:
            pinfo = proc.info
            # Skip the process with PID 0
            if pinfo['pid'] == 0:
                continue
                
            # Get current CPU percent without additional delay
            raw_cpu_percent = proc.cpu_percent(interval=None)
            # Normalize CPU percent by dividing by the number of CPU cores
            pinfo['cpu_percent'] = raw_cpu_percent / cpu_count if cpu_count else raw_cpu_percent
            processes.append(pinfo)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
    
    # Sort by CPU usage for efficiency (so server doesn't need to)
    processes.sort(key=lambda x: x.get('cpu_percent', 0), reverse=True)
    return processes[:100]  # Limit to top 100 processes for efficiency

def collect_system_info():
    """Collect general system information"""
    cpu_usage = psutil.cpu_percent(interval=0.5)  # Slightly longer interval for accuracy
    memory = psutil.virtual_memory()
    
    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "cpu_count": psutil.cpu_count(),
        "cpu_usage": cpu_usage,
        "memory_total": memory.total,
        "memory_available": memory.available,
        "machine_id": get_machine_id()
    }

def send_data(data, server_url):
    """Send data to server and return potentially updated reporting interval"""
    try:
        print(f"Sending data to: {server_url}")
        response = requests.post(server_url, json=data, timeout=10)
        if response.status_code == 200:
            # Try to get updated interval from response
            try:
                result = response.json()
                if 'interval' in result and isinstance(result['interval'], int):
                    return result['interval']
            except:
                pass  # If we can't parse the response, keep current interval
        else:
            print(f"Error: Server returned status {response.status_code}")
        return data['interval']  # Return current interval if no update
    except Exception as e:
        print(f"Connection error: {str(e)}")
        # If connection fails multiple times, slow down reporting to avoid flooding logs
        failed_connections_count = getattr(send_data, 'failed_connections', 0) + 1
        send_data.failed_connections = failed_connections_count
        
        if failed_connections_count > 5:
            print(f"Multiple connection failures. Slowing down reporting rate to avoid flooding.")
            return min(60, data['interval'] * 2)  # Back off gradually, max 60 seconds
        return data['interval']  # Return current interval on error

def main():
    """Main agent function"""
    # Check if this is the first run
    if not os.path.exists(CONFIG_FILE):
        # Directly use the default server URL without showing the configuration window
        server_url = DEFAULT_SERVER_URL
        print(f"Using default server URL: {server_url}")
        
        # Add to startup on first run
        if add_to_startup():
            print("Added to Windows startup")
        else:
            print("Failed to add to Windows startup")
    else:
        # Load configuration
        config = load_config()
        server_url = config["server_url"]

    # Parse command line arguments
    parser = argparse.ArgumentParser(description='System monitoring agent')
    parser.add_argument('--interval', type=int, default=REPORT_INTERVAL,
                        help=f'Reporting interval in seconds (default: {REPORT_INTERVAL})')
    parser.add_argument('--server', type=str, help='Server URL')
    parser.add_argument('--setup', action='store_true', help='Show setup window to reconfigure server URL')
    args = parser.parse_args()
    
    # Show setup window if requested
    if args.setup:
        print("Showing setup window...")
        new_server_url = show_config_window()
        if new_server_url:
            server_url = new_server_url
            print(f"Configuration updated. Using server URL: {server_url}")
    
    # Update configuration from command line
    if args.server:
        server_url = args.server
        print(f"Using server URL from command line: {server_url}")
    
    report_interval = max(5, args.interval)  # Ensure at least 5 seconds
    
    print(f"Monitoring agent started. Reporting to {server_url} every {report_interval} seconds.")
    print("No server running at this URL? Use --setup to reconfigure or --server to specify a different URL.")
    
    # Reset failed connections counter
    send_data.failed_connections = 0
    
    while True:
        try:
            start_time = time.time()
            
            # Collect data
            system_info = collect_system_info()
            processes = collect_process_info()
            
            # Prepare data package
            data = {
                "system": system_info,
                "processes": processes,
                "timestamp": start_time,
                "interval": report_interval
            }
            
            # Send to server and get potentially updated interval
            new_interval = send_data(data, server_url)
            if new_interval != report_interval:
                new_interval = max(5, new_interval)  # Ensure minimum 5 seconds
                print(f"Server requested interval change: {report_interval}s → {new_interval}s")
                report_interval = new_interval
            
            # Calculate sleep time more precisely
            elapsed = time.time() - start_time
            sleep_time = max(0.1, report_interval - elapsed)
            
            time.sleep(sleep_time)
            
        except KeyboardInterrupt:
            print("Monitoring agent stopped by user.")
            break
        except Exception as e:
            print(f"Error: {e}")
            time.sleep(report_interval)

if __name__ == "__main__":
    main()