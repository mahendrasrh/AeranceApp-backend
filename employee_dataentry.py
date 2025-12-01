import pandas as pd
import requests
import json
import os

# --- Configuration Section ---


# --- Data Processing and Upload Function ---

def upload_employee_data(excel_path, token, api_url):
    """
    Reads employee data from an Excel file, formats it, and uploads it to the API.
    """
    
    # Define the API endpoint URL for adding employees
    endpoint = f"{api_url}/employees"
    
    # Headers for authentication and JSON content type
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }
    
    # 1. Read the Excel file
    print(f"Reading data from: {excel_path}...")
    try:
        # Read the first sheet of the Excel file
        data_types = {
            'Staff Code': str,
            'Bank Account Number': str,
            'PAN Number': str
        }
        
        df = pd.read_excel(excel_path, dtype=data_types).fillna('')
        # df = pd.read_excel(excel_path).fillna('')
        print(f"Found {len(df)} rows of employee data.")
    except FileNotFoundError:
        print(f"ERROR: Excel file not found at path: {excel_path}")
        return
    except Exception as e:
        print(f"ERROR: Could not read Excel file. Ensure it is a valid format. Error: {e}")
        return

    # 2. Iterate through rows and post data
    success_count = 0
    failure_count = 0
    
    for index, row in df.iterrows():
        # Map Excel column names to API payload keys
        
        # Ensure Staff Code is treated as a string to preserve leading zeros if present
        employee_id_str = str(row.get('Staff Code', '')).strip()
        
        # The /api/employees endpoint requires a minimal salary_details object
        salary_details_template = {
            "base_salary": 0.0,
            "bonus": 0.0,
            "deductions": 0.0
        }
        
        payload = {
            # Required fields:
            "employee_id": employee_id_str, # Mapped from 'Staff Code'
            "employee_name": str(row.get('Employee Name', '')).strip(),
            "designation": str(row.get('Designation', '')).strip(),
            "department": str(row.get('Department', '')).strip(),
            "bank_account_number": str(row.get('Bank Account Number', '')).strip(),
            "pan_number": str(row.get('PAN Number', '')).strip(),
            
            # Optional fields:
            "bank_name": str(row.get('Bank Name', '')).strip(),
            "work_location": str(row.get('Work Location', '')).strip(),
            
            # Default salary structure (assuming no salary data in this initial upload)
            "salary_details": salary_details_template 
        }

        # Validate mandatory fields before posting
        mandatory_fields = [
            'employee_id', 'employee_name', 'designation', 
            'department', 'bank_account_number', 'pan_number'
        ]
        
        if not all(payload.get(field) for field in mandatory_fields):
            print(f"SKIP (Row {index + 2}): Missing mandatory data for Staff Code {employee_id_str}. Skipping row.")
            failure_count += 1
            continue
            
        print(f"Attempting to upload employee: {payload['employee_name']} ({employee_id_str})...")

        try:
            response = requests.post(endpoint, headers=headers, json=payload)
            response_data = response.json()
            
            if response.status_code == 201:
                print(f"SUCCESS: {payload['employee_name']} added. DB ID: {response_data.get('employee_db_id')}")
                success_count += 1
            else:
                # Handle API error response
                message = response_data.get('message', 'No specific error message.')
                print(f"FAILURE (Row {index + 2}): Status {response.status_code} - {message}. Data: {payload}")
                failure_count += 1

        except requests.exceptions.RequestException as e:
            print(f"CRITICAL ERROR (Row {index + 2}): Network or connection issue for {payload['employee_name']}. Error: {e}")
            failure_count += 1
        except json.JSONDecodeError:
            print(f"CRITICAL ERROR (Row {index + 2}): Received non-JSON response. Status: {response.status_code}. Response: {response.text}")
            failure_count += 1

    # 3. Summary
    print("\n--- Upload Summary ---")
    print(f"Total Rows Processed: {len(df)}")
    print(f"Successful Uploads: {success_count}")
    print(f"Failed Uploads: {failure_count}")
    print("----------------------")


if __name__ == "__main__":
    # TODO: REPLACE WITH YOUR ACTUAL API ENDPOINT BASE URL
    API_BASE_URL = "http://localhost:5000/api" 

    # TODO: REPLACE WITH YOUR ADMIN JWT TOKEN (Obtained after successful login)
    ADMIN_JWT_TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ1c2VybmFtZSI6Ik5pdGhpbiIsInJvbGUiOiJhZG1pbiIsInRlbmFudF9pZCI6IjBDQjNFOCIsImV4cCI6MTc2NDA1NDgwOCwiaWF0IjoxNzY0MDQ3NjA4fQ.qXRBtrBYp_1ltqQYq3nto_EB4LXLKWFoKAGEniUsUqg"

    # TODO: REPLACE WITH THE PATH TO YOUR EXCEL FILE
    EXCEL_FILE_PATH = "User Details.xlsx" 
        # Check if the token is set
    if ADMIN_JWT_TOKEN == "YOUR_ADMIN_JWT_TOKEN_HERE" or not ADMIN_JWT_TOKEN:
        print("FATAL ERROR: Please set the 'ADMIN_JWT_TOKEN' variable in the script.")
    else:
        # Run the upload process
        upload_employee_data(EXCEL_FILE_PATH, ADMIN_JWT_TOKEN, API_BASE_URL)