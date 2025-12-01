import os
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from pymongo import MongoClient
from dotenv import load_dotenv
from werkzeug.utils import secure_filename
import urllib.parse
import jwt 
from datetime import datetime, timedelta, timezone
from functools import wraps 
from flask_bcrypt import Bcrypt 
import uuid 
from bson.objectid import ObjectId
from bson.json_util import dumps

# --- New Imports for PDF Generation and Data Processing ---
import pandas as pd
import numpy as np
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
# ---

# --- Logging Imports and Configuration ---
import logging
from logging.handlers import RotatingFileHandler
# ---

# --- Configuration & Initialization ---

# Ensure username and password are URL-encoded if they contain special characters
username = urllib.parse.quote_plus('anithin234')
password = urllib.parse.quote_plus('nituratu143')

# !!! IMPORTANT: Replace with a strong, secret key for JWT signing
SECRET_KEY = 'your_super_secret_jwt_key_here_please_change' 

# Load environment variables
load_dotenv()

app = Flask(__name__)
# Enable CORS for all origins, allowing the React frontend to communicate
CORS(app, resources={r"/api/*": {
    # Specify the allowed frontend origins
    "origins": ["http://localhost:3001", "http://127.0.0.1:3000","http://40.192.27.186"],
    "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    "allow_headers": ["Content-Type", "Authorization", "x-access-token"],
    # MANDATORY FIX: This is needed when the frontend sends requests with credentials (cookies/auth headers).
    "supports_credentials": True, 
    "max_age": 86400  # Cache preflight response for 24 hours
}})
bcrypt = Bcrypt(app) # Initialize Bcrypt

# --- Logging Setup ---
# Set up file handler to log to 'app.log', rotating the file after 10KB, keeping 3 backups.
handler = RotatingFileHandler('app.log', maxBytes=10000, backupCount=3)
formatter = logging.Formatter(
    '[%(asctime)s] %(levelname)s in %(module)s: %(message)s'
)
handler.setFormatter(formatter)
app.logger.addHandler(handler)
app.logger.setLevel(logging.INFO)
# Log initial setup information
app.logger.info("Application starting up...")
# ---

# Construct MongoDB URI
MONGO_URI = f"mongodb+srv://{username}:{password}@cluster0.ybvjulm.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0"
if '?' in MONGO_URI:
    MONGO_URI += '&tlsAllowInvalidCertificates=true'
else:
    MONGO_URI += '?tlsAllowInvalidCertificates=true'
app.logger.info(f"MongoDB connection attempt using URI.") # Changed print to logging

# MongoDB connection
client = None
db = None
employees_collection = None # RENAMED from students_collection
users_collection = None 
tenants_collection = None 
# RENAMED: Collection for storing salary/report configurations per tenant
report_configs_collection = None 

try:
    client = MongoClient(MONGO_URI)
    db = client.get_database("Salary_Reporting_DB") # Updated Database name
    employees_collection = db.employees_info # RENAMED
    users_collection = db.users 
    tenants_collection = db.tenants 
    report_configs_collection = db.report_configs # RENAMED
    client.admin.command('ping') 
    app.logger.info("Successfully connected to MongoDB!") 
    
except Exception as e:
    app.logger.error(f"FATAL ERROR: Failed to connect to MongoDB: {e}")


# Upload configuration (for employee documents/photos and excel uploads)
UPLOAD_FOLDER = 'uploads'
PDF_OUTPUT_FOLDER = 'generated_payslips' # New folder for generated PDFs

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)
if not os.path.exists(PDF_OUTPUT_FOLDER):
    os.makedirs(PDF_OUTPUT_FOLDER)
    
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['PDF_OUTPUT_FOLDER'] = PDF_OUTPUT_FOLDER # New config
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024
# Allow common document, image, and Excel extensions
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'pdf', 'doc', 'docx', 'xlsx', 'xls'} 

def allowed_file(filename):
    """Checks if the file extension is allowed."""
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# --- Helper Function for ID Formatting ---

def format_document_id(doc):
    """Converts BSON ObjectId to a simple string ID for the frontend."""
    if doc and '_id' in doc:
        # Convert ObjectId to string and save it to a new 'id' field
        doc['id'] = str(doc['_id'])
        # Remove the BSON ObjectId object
        del doc['_id'] 
    return doc

# --- Authentication and Authorization Decorators ---

def token_required(f):
    """Decorator to check for a valid JWT token in the request headers."""
    @wraps(f)
    def decorated(*args, **kwargs):
        token = None
        if 'Authorization' in request.headers:
            auth_header = request.headers['Authorization']
            if auth_header.startswith('Bearer '):
                token = auth_header.split(' ')[1]

        if not token:
            app.logger.warning("Token missing in request header.")
            return jsonify({'message': 'Token is missing!'}), 401

        try:
            data = jwt.decode(token, SECRET_KEY, algorithms=["HS256"])
            request.current_user = data
            app.logger.info(f"User {data.get('username')} (Tenant {data.get('tenant_id')}) authenticated.")
        except jwt.ExpiredSignatureError:
            app.logger.warning("Expired token received.")
            return jsonify({'message': 'Token is expired!'}), 401
        except jwt.InvalidTokenError:
            app.logger.error("Invalid token received.")
            return jsonify({'message': 'Token is invalid!'}), 401

        return f(*args, **kwargs)

    return decorated

def admin_required(f):
    """Decorator to ensure the logged-in user has the 'admin' role."""
    @wraps(f)
    @token_required 
    def decorated(*args, **kwargs):
        if request.current_user.get('role') != 'admin':
            app.logger.warning(f"Access denied for user {request.current_user.get('username')}: Admin required.")
            return jsonify({'message': 'Permission denied: Admin access required!'}), 403
        return f(*args, **kwargs)
    return decorated

# --- Tenant and User Registration Routes ---

@app.route('/api/register_tenant', methods=['POST'])
def register_tenant():
    """
    Registers a new company (tenant) and creates its initial administrator user.
    """
    if client is None or users_collection is None or tenants_collection is None:
        return jsonify({"error": "Database connection not established."}), 500

    data = request.get_json()
    
    required_fields = ['institution_name', 'admin_username', 'admin_password']
    if not all(field in data for field in required_fields):
        app.logger.warning(f"Tenant registration failed: Missing fields in request.")
        return jsonify({'message': 'Missing required fields: institution_name, admin_username, admin_password'}), 400

    institution_name = data['institution_name'] # Company name is used here
    admin_username = data['admin_username']
    admin_password = data['admin_password']

    new_tenant_id = str(uuid.uuid4().hex)[:6].upper()
    while tenants_collection.find_one({"tenant_id": new_tenant_id}): # Ensure unique ID
        new_tenant_id = str(uuid.uuid4().hex)[:6].upper() 
    
    if tenants_collection.find_one({"name": institution_name}):
        app.logger.warning(f"Tenant registration conflict: Company name '{institution_name}' already registered.")
        return jsonify({'message': f"Company name '{institution_name}' is already registered."}), 409

    tenant_data = {
        "tenant_id": new_tenant_id,
        "name": institution_name,
        "date_registered": datetime.now(timezone.utc).isoformat()
    }

    hashed_password = bcrypt.generate_password_hash(admin_password).decode('utf-8')
    admin_user_data = {
        "username": admin_username,
        "password": hashed_password,
        "role": "admin",
        "tenant_id": new_tenant_id 
    }

    try:
        if users_collection.find_one({"username": admin_username}):
            app.logger.warning(f"Admin username conflict during tenant registration: '{admin_username}' globally taken.")
            return jsonify({'message': f"Admin username '{admin_username}' is already taken."}), 409

        tenants_collection.insert_one(tenant_data)
        users_collection.insert_one(admin_user_data)
        app.logger.info(f"New Tenant (Company) '{institution_name}' registered with ID: {new_tenant_id}. Admin user '{admin_username}' created.")

        return jsonify({
            "message": f"Company '{institution_name}' registered successfully.",
            "tenant_id": new_tenant_id,
            "admin_username": admin_username,
            "login_instructions": "Use this tenant_id along with the admin username and password to log in."
        }), 201

    except Exception as e:
        app.logger.error(f"Error during tenant registration for {institution_name}: {e}")
        return jsonify({"error": "Server error during registration. Please try again."}), 500


@app.route('/api/login', methods=['POST'])
def login():
    """
    Handles user login. Issues a JWT containing role and tenant_id.
    """
    if client is None or users_collection is None:
        return jsonify({"error": "Database connection not established."}), 500

    auth = request.get_json()

    if not auth or not auth.get('username') or not auth.get('password') or not auth.get('tenant_id'):
        app.logger.warning("Login attempt failed: Missing credentials or tenant_id.")
        return jsonify({'message': 'Missing username, password, or tenant_id'}), 400

    user = users_collection.find_one({
        'username': auth['username'],
        'tenant_id': auth['tenant_id']
    })

    if not user:
        app.logger.warning(f"Login failed for username '{auth['username']}' and tenant '{auth['tenant_id']}': User not found.")
        return jsonify({'message': 'Login failed: Invalid credentials'}), 401
    
    if bcrypt.check_password_hash(user['password'], auth['password']):
        
        payload = {
            'username': user['username'],
            'role': user['role'],
            'tenant_id': user['tenant_id'], 
            'exp': datetime.now(timezone.utc) + timedelta(hours=2), # Token now expires in 2 hours,
            'iat': datetime.now(timezone.utc)
        }
        
        token = jwt.encode(payload, SECRET_KEY, algorithm="HS256")
        
        app.logger.info(f"User '{user['username']}' successfully logged in for tenant {user['tenant_id']}.")
        
        return jsonify({
            'username': user['username'],
            'token': token, 
            'role': user['role'], 
            'tenant_id': user['tenant_id']
        }), 200

    app.logger.warning(f"Login failed for username '{auth['username']}' and tenant '{auth['tenant_id']}': Incorrect password.")
    return jsonify({'message': 'Login failed: Invalid credentials'}), 401

@app.route('/api/users', methods=['POST'])
@admin_required
def add_user():
    """
    Admin route to add a new staff member (user) to the current tenant.
    
    The request body must include: username, password, and role ('staff' or 'admin').
    """
    if client is None or users_collection is None:
        return jsonify({"error": "Database connection not established."}), 500

    data = request.get_json()
    tenant_id = request.current_user['tenant_id']
    
    required_fields = ['username', 'password', 'role']
    if not all(field in data for field in required_fields):
        app.logger.warning(f"User creation failed for tenant {tenant_id}: Missing required fields.")
        return jsonify({'message': 'Missing required fields: username, password, role'}), 400

    username = data['username']
    password = data['password']
    role = data['role']
    
    # Restrict roles that can be created
    allowed_roles = ['staff', 'admin']
    if role not in allowed_roles:
        return jsonify({'message': f"Invalid role specified. Must be one of: {', '.join(allowed_roles)}"}), 400

    # 1. Check if the username is unique within the tenant
    if users_collection.find_one({"username": username, "tenant_id": tenant_id}):
        app.logger.warning(f"User creation conflict: Username '{username}' already exists in tenant {tenant_id}.")
        return jsonify({'message': f"Username '{username}' already exists in your institution."}), 409

    try:
        hashed_password = bcrypt.generate_password_hash(password).decode('utf-8')
        
        new_user_data = {
            "username": username,
            "password": hashed_password,
            "role": role,
            "tenant_id": tenant_id, 
            "date_created": datetime.now(timezone.utc).isoformat()
        }

        users_collection.insert_one(new_user_data)
        
        app.logger.info(f"New user '{username}' ({role}) created by admin for tenant {tenant_id}.")

        return jsonify({
            "message": "User '{username}' created successfully.",
            "role": role,
            "tenant_id": tenant_id
        }), 201

    except Exception as e:
        app.logger.error(f"Error during user creation for tenant {tenant_id}: {e}")
        return jsonify({"error": "Server error during user creation. Please try again."}), 500

# --- Employee Management CRUD Routes ---

@app.route('/api/employees', methods=['GET'])
@token_required
def get_all_employees():
    """Retrieves all employees belonging to the current tenant."""
    if employees_collection is None:
        return jsonify({"error": "Database collection not available."}), 500
        
    tenant_id = request.current_user['tenant_id']
    
    try:
        # Filter employees by the authenticated user's tenant_id
        employees = employees_collection.find({"tenant_id": tenant_id})
        
        # 1. Convert the cursor to a list
        employee_list = list(employees)
        
        # 2. Format the IDs before sending to frontend
        formatted_employees = [format_document_id(e) for e in employee_list]
        
        # 3. Use jsonify for the final response
        return jsonify(formatted_employees), 200
        
    except Exception as e:
        app.logger.error(f"Error retrieving employees for tenant {tenant_id}: {e}")
        return jsonify({"error": "Failed to fetch employee data."}), 500

@app.route('/api/employees', methods=['POST'])
@admin_required
def add_employee():
    """Adds a new employee record with salary and bank details for the current tenant."""
    if employees_collection is None:
        return jsonify({"error": "Database collection not available."}), 500
        
    data = request.get_json()
    tenant_id = request.current_user['tenant_id']
    
    # Required fields now use 'employee_name' instead of 'first_name' and 'last_name'
    required_fields = ['employee_name', 'designation', 'department', 'employee_id', 'bank_account_number', 'pan_number']
    if not all(field in data for field in required_fields):
        missing = [field for field in required_fields if field not in data]
        app.logger.warning(f"Attempt to add employee failed: Missing required fields {missing} for tenant {tenant_id}.")
        return jsonify({'message': f'Missing required fields: {", ".join(missing)}. (Note: employee_id is your Staff Code)'}), 400

    # Ensure the employee ID number (Staff Code) is unique within the tenant
    if employees_collection.find_one({"tenant_id": tenant_id, "employee_id": data['employee_id']}):
        app.logger.warning(f"Employee ID (Staff Code) {data['employee_id']} already exists for tenant {tenant_id}.")
        return jsonify({'message': 'Employee ID (Staff Code) number already exists in this company.'}), 409

    employee_data = {
        **data,
        "tenant_id": tenant_id, # Scope the document to the current tenant
        "date_added": datetime.now(timezone.utc).isoformat(),
        
        # Mapping User-provided fields (Staff Code is employee_id)
        "employee_name": data.get('employee_name'), # Using the combined name field
        "designation": data.get('designation'),
        "bank_name": data.get('bank_name', None),
        "bank_account_number": data.get('bank_account_number'), # Required
        "pan_number": data.get('pan_number'), # Required
        "work_location": data.get('work_location', None),
        
        # Initial salary fields structure for reporting
        "salary_details": data.get("salary_details", {
            "base_salary": 0.0,
            "bonus": 0.0,
            "deductions": 0.0,
            "last_paid_date": None
        }),
        "document_filename": None # For employee documents/proofs
    }
    
    # Removed explicit first_name and last_name from the data structure
    employee_data.pop('first_name', None)
    employee_data.pop('last_name', None)

    try:
        result = employees_collection.insert_one(employee_data)
        app.logger.info(f"Employee {data['employee_id']} added by admin for tenant {tenant_id}.")
        
        return jsonify({
            "message": "Employee added successfully.",
            "employee_db_id": str(result.inserted_id)
        }), 201
    except Exception as e:
        app.logger.error(f"Error adding employee for tenant {tenant_id}: {e}")
        return jsonify({"error": "Failed to add employee data."}), 500

@app.route('/api/employees/<employee_db_id>', methods=['GET'])
@token_required
def get_employee(employee_db_id):
    """Retrieves a single employee by database ID, ensuring they belong to the current tenant."""
    if employees_collection is None:
        return jsonify({"error": "Database collection not available."}), 500
        
    tenant_id = request.current_user['tenant_id']
    
    try:
        # Validate that the ID is a valid ObjectId format
        if not ObjectId.is_valid(employee_db_id):
            return jsonify({"message": "Invalid employee ID format."}), 400
            
        employee = employees_collection.find_one({
            "_id": ObjectId(employee_db_id),
            "tenant_id": tenant_id
        })
        
        if employee:
            # Format the ID before responding
            formatted_employee = format_document_id(employee)
            return jsonify(formatted_employee), 200
        else:
            app.logger.warning(f"Employee ID {employee_db_id} not found or access denied for tenant {tenant_id}.")
            return jsonify({"message": "Employee not found or access denied."}), 404
            
    except Exception as e:
        app.logger.error(f"Error retrieving employee {employee_db_id}: {e}")
        return jsonify({"error": "Failed to fetch employee data."}), 500

@app.route('/api/employees/<employee_db_id>', methods=['PUT'])
@admin_required
def update_employee(employee_db_id):
    """Updates an existing employee's record, ensuring they belong to the current tenant."""
    if employees_collection is None:
        return jsonify({"error": "Database collection not available."}), 500
        
    data = request.get_json()
    tenant_id = request.current_user['tenant_id']
    
    try:
        if not ObjectId.is_valid(employee_db_id):
            return jsonify({"message": "Invalid employee ID format."}), 400

        # Prevent updating the tenant_id, _id, or the newly introduced 'id' field
        data.pop('tenant_id', None)
        data.pop('_id', None)
        data.pop('id', None) 
        
        update_result = employees_collection.update_one(
            {
                "_id": ObjectId(employee_db_id),
                "tenant_id": tenant_id
            },
            {"$set": data}
        )
        
        if update_result.matched_count == 0:
            app.logger.warning(f"Update failed: Employee ID {employee_db_id} not found or access denied for tenant {tenant_id}.")
            return jsonify({"message": "Employee not found or access denied."}), 404
        
        app.logger.info(f"Employee ID {employee_db_id} updated by admin for tenant {tenant_id}.")
        return jsonify({"message": "Employee updated successfully."}), 200
        
    except Exception as e:
        app.logger.error(f"Error updating employee {employee_db_id}: {e}")
        return jsonify({"error": "Failed to update employee data."}), 500

@app.route('/api/employees/<employee_db_id>', methods=['DELETE'])
@admin_required
def delete_employee(employee_db_id):
    """Deletes an employee record, ensuring they belong to the current tenant."""
    if employees_collection is None:
        return jsonify({"error": "Database collection not available."}), 500
        
    tenant_id = request.current_user['tenant_id']
    
    try:
        if not ObjectId.is_valid(employee_db_id):
            return jsonify({"message": "Invalid employee ID format."}), 400

        # Before deleting, find the employee to see if a document needs to be deleted
        employee = employees_collection.find_one({
            "_id": ObjectId(employee_db_id),
            "tenant_id": tenant_id
        })
        
        if not employee:
            app.logger.warning(f"Deletion failed: Employee ID {employee_db_id} not found or access denied for tenant {tenant_id}.")
            return jsonify({"message": "Employee not found or access denied."}), 404

        delete_result = employees_collection.delete_one({"_id": ObjectId(employee_db_id), "tenant_id": tenant_id})
        
        if delete_result.deleted_count > 0:
            app.logger.info(f"Employee ID {employee_db_id} deleted by admin for tenant {tenant_id}.")
            
            # If a document exists, attempt to delete the file from the disk
            document_filename = employee.get('document_filename')
            if document_filename:
                file_path = os.path.join(app.config['UPLOAD_FOLDER'], document_filename)
                if os.path.exists(file_path):
                    os.remove(file_path)
                    app.logger.info(f"Deleted associated document file: {document_filename}")
                else:
                    app.logger.warning(f"Document file not found on disk: {document_filename}")

            return jsonify({"message": "Employee and associated document (if any) deleted successfully."}), 200
        else:
            return jsonify({"message": "Employee not found or access denied."}), 404
            
    except Exception as e:
        app.logger.error(f"Error deleting employee {employee_db_id}: {e}")
        return jsonify({"error": "Failed to delete employee data."}), 500

# --- Document Upload and Serving Routes ---

@app.route('/api/upload_document/<employee_db_id>', methods=['POST'])
@admin_required
def upload_document(employee_db_id):
    """Uploads a document/photo for a specific employee and updates the employee record."""
    if employees_collection is None:
        return jsonify({"error": "Database collection not available."}), 500

    tenant_id = request.current_user['tenant_id']
    
    if 'file' not in request.files:
        return jsonify({'message': 'No file part in the request'}), 400
        
    file = request.files['file']
    
    if file.filename == '':
        return jsonify({'message': 'No file selected for uploading'}), 400
        
    if file and allowed_file(file.filename):
        try:
            if not ObjectId.is_valid(employee_db_id):
                return jsonify({"message": "Invalid employee ID format."}), 400

            # 1. Find the employee and verify tenant access
            employee = employees_collection.find_one({
                "_id": ObjectId(employee_db_id),
                "tenant_id": tenant_id
            })

            if not employee:
                app.logger.warning(f"Document upload failed: Employee ID {employee_db_id} not found or access denied for tenant {tenant_id}.")
                return jsonify({"message": "Employee not found or access denied."}), 404

            # 2. Delete existing document if it exists
            old_filename = employee.get('document_filename') 
            if old_filename:
                old_file_path = os.path.join(app.config['UPLOAD_FOLDER'], old_filename)
                if os.path.exists(old_file_path):
                    os.remove(old_file_path)
                    app.logger.info(f"Removed old document file: {old_filename}")

            # 3. Save the new file
            filename_base = f"{tenant_id}_{employee_db_id}"
            ext = file.filename.rsplit('.', 1)[1].lower()
            new_filename = secure_filename(f"{filename_base}.{ext}")
            
            file_path = os.path.join(app.config['UPLOAD_FOLDER'], new_filename)
            file.save(file_path)

            # 4. Update the employee record
            update_result = employees_collection.update_one(
                {"_id": ObjectId(employee_db_id), "tenant_id": tenant_id},
                {"$set": {"document_filename": new_filename}}
            )

            if update_result.matched_count == 1:
                app.logger.info(f"Document for employee {employee_db_id} saved as {new_filename} and record updated.")
                return jsonify({
                    'message': 'Document successfully uploaded and linked.',
                    'filename': new_filename
                }), 200
            else:
                app.logger.error(f"DB update failed after successful file save for employee {employee_db_id}.")
                return jsonify({"error": "File saved, but failed to update employee record."}), 500


        except Exception as e:
            app.logger.error(f"Error during document upload for employee {employee_db_id}: {e}")
            return jsonify({'message': f'File upload failed: {e}'}), 500
    else:
        return jsonify({'message': f'Allowed file types are: {", ".join(ALLOWED_EXTENSIONS)}'}), 400

@app.route('/uploads/<filename>', methods=['GET'])
def uploaded_file(filename):
    """Serves the uploaded files (employee documents/photos)."""
    # NOTE: This endpoint is public for ease of embedding/viewing documents.
    try:
        return send_from_directory(app.config['UPLOAD_FOLDER'], filename)
    except FileNotFoundError:
        return jsonify({"message": "File not found."}), 404

# --- Report Configuration Routes ---

@app.route('/api/report_config', methods=['GET'])
@token_required
def get_report_config():
    """Retrieves salary report configuration (e.g., list of departments, reporting fields) for the current tenant."""
    if report_configs_collection is None:
        return jsonify({"error": "Database collection not available."}), 500
        
    tenant_id = request.current_user['tenant_id']
    
    try:
        # Configuration is stored as a single document per tenant
        config = report_configs_collection.find_one({"tenant_id": tenant_id})
        
        if config:
            # Format the ID before responding
            formatted_config = format_document_id(config)
            return jsonify(formatted_config), 200
        else:
            # Return an empty default configuration if none exists yet
            # Updated default report fields to include all identifiers
            return jsonify({
                "tenant_id": tenant_id,
                "departments": ["HR", "Finance", "Engineering", "Sales"],
                "report_fields": [
                    "employee_id", "employee_name", 
                    "designation", "department", "work_location",
                    "bank_name", "bank_account_number", "pan_number",
                    "base_salary", "bonus", "deductions"
                ],
                "message": "Default configuration returned. Please use POST to customize."
            }), 200
    except Exception as e:
        app.logger.error(f"Error retrieving config for tenant {tenant_id}: {e}")
        return jsonify({"error": "Failed to fetch configuration data."}), 500

@app.route('/api/report_config', methods=['POST'])
@admin_required
def update_report_config():
    """Sets or updates salary report configuration for the current tenant."""
    if report_configs_collection is None:
        return jsonify({"error": "Database collection not available."}), 500
        
    data = request.get_json()
    tenant_id = request.current_user['tenant_id']
    
    # Simple validation example: ensure required lists are present
    if 'departments' not in data or not isinstance(data['departments'], list) or \
       'report_fields' not in data or not isinstance(data['report_fields'], list):
        return jsonify({'message': 'Configuration must contain "departments" and "report_fields" lists.'}), 400

    config_data = {
        "tenant_id": tenant_id,
        "departments": data['departments'],
        "report_fields": data['report_fields'],
        "last_updated": datetime.now(timezone.utc).isoformat()
    }
    
    try:
        # Use upsert=True to insert if the document doesn't exist, or update if it does
        result = report_configs_collection.update_one(
            {"tenant_id": tenant_id},
            {"$set": config_data},
            upsert=True
        )
        
        app.logger.info(f"Report Configuration updated by admin for tenant {tenant_id}.")
        
        return jsonify({
            "message": "Configuration saved successfully.",
            "tenant_id": tenant_id
        }), 200
    except Exception as e:
        app.logger.error(f"Error updating config for tenant {tenant_id}: {e}")
        return jsonify({"error": "Failed to save configuration data."}), 500

# =========================================================================
# === PAYSLIP GENERATION LOGIC (Integrated from User's code) =============
# =========================================================================

# --- PDF Generation Helpers ---

def number_to_words_indian_rupees(number):
    """
    Converts a number (e.g., 12345.67) to words in Indian Rupees format.
    
    This function has been copied directly from the user's provided code.
    """
    
    # 1. Prepare Data Structures
    words = {
        0: 'Zero', 1: 'One', 2: 'Two', 3: 'Three', 4: 'Four', 5: 'Five',
        6: 'Six', 7: 'Seven', 8: 'Eight', 9: 'Nine', 10: 'Ten',
        11: 'Eleven', 12: 'Twelve', 13: 'Thirteen', 14: 'Fourteen',
        15: 'Fifteen', 16: 'Sixteen', 17: 'Seventeen', 18: 'Eighteen',
        19: 'Nineteen'
    }
    tens = {
        2: 'Twenty', 3: 'Thirty', 4: 'Forty', 5: 'Fifty', 
        6: 'Sixty', 7: 'Seventy', 8: 'Eighty', 9: 'Ninety'
    }
    groups = {
        0: '', # 1 to 99
        1: 'Thousand',# 1,000 to 99,000
        2: 'Lakh', # 1,00,000 to 99,00,000
        3: 'Crore', # 1,00,00,000 to 99,00,00,000
        4: 'Arab' # 1,00,00,00,000 onwards (for completeness)
    }

    # Helper function to convert a 3-digit number to words
    def convert_three_digits(n):
        text = ''
        n = int(n)
        
        if n >= 100:
            text += words[n // 100] + ' Hundred '
            n %= 100
            
        if n > 0:
            if text:
                text += 'and '
            if n < 20:
                text += words[n]
            else:
                text += tens[n // 10]
                if n % 10 != 0:
                    text += ' ' + words[n % 10]
        return text.strip()

    # Helper function for grouping and processing
    def process_groups(num_str):
        if not num_str or num_str == '0':
            return words[0]
        
        groups_list = [num_str[-3:]]
        num_str = num_str[:-3]
        while num_str:
            groups_list.append(num_str[-2:])
            num_str = num_str[:-2]
        
        groups_list.reverse()
        
        result_words = []
        
        for i, group in enumerate(groups_list):
            group_value = int(group)
            
            if group_value == 0:
                continue
            
            group_words = convert_three_digits(group)
            
            unit_index = len(groups_list) - 1 - i
            unit = groups[unit_index]
            
            result_words.append(group_words + ' ' + unit)
            
        return ' '.join(result_words).strip()

    # 2. Main Logic: Separate Rupees and Païse
    num_str = str(number).replace(',', '')
    
    if '.' in num_str:
        rupees_str, paise_str = num_str.split('.')
        paise_str = (paise_str + '00')[:2]
    else:
        rupees_str = num_str
        paise_str = '00'
        
    rupees_words = process_groups(rupees_str)
    paise_value = int(paise_str)
    
    if paise_value > 0:
        paise_words = convert_three_digits(paise_value)
        # Modified to match the user's expected output format ("...Païse Sixty-Seven Only")
        final_result = (
            f"{rupees_words} Rupees and {paise_words} Païse Only"
        )
    else:
        # No paise
        final_result = (
            f"{rupees_words} Rupees Only"
        )
            
    return final_result

# --- PDF Configuration & Setup ---

AERANCE_PINK = '#A02B93'
# NOTE: The logo file must be available in the 'uploads' folder for this to work.
LOGO_PATH = "Aerancelogo.png" 
LOGO_PIXEL_WIDTH = 941.59
LOGO_PIXEL_HEIGHT = 191.72
LOGO_ASPECT_RATIO = LOGO_PIXEL_WIDTH / LOGO_PIXEL_HEIGHT

# Set logo width to 1.5 inches for better visibility in a small scale
LOGO_WIDTH_INCH = 1.5 * inch 
LOGO_HEIGHT_INCH = LOGO_WIDTH_INCH / LOGO_ASPECT_RATIO

FONT_NAME = 'DejaVuSans'
FONT_FILE = 'DejaVuSans.ttf' 
RUPEE_SYMBOL = '\u20b9'

RUPEE_FONT = 'Helvetica' # Default fallback
# Font registration is skipped in this environment unless the file is guaranteed to be present.

BASE_TABLE_CMDS = [
    ('GRID', (0, 0), (-1, -1), 0.5, colors.black), 
    ('BOX', (0, 0), (-1, -1), 1, colors.black),
    ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
    ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
    ('LEFTPADDING', (0, 0), (-1, -1), 6),
    ('RIGHTPADDING', (0, 0), (-1, -1), 6),
    ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ('TOPPADDING', (0, 0), (-1, -1), 4),
]

def format_rupee(amount, styles):
    """Returns a ReportLab Paragraph object for a Rupee amount using the best available font."""
    # Ensure amount is float and formatted with commas and two decimals
    amount_str = f"{float(amount):,.2f}"
    if RUPEE_FONT == 'Helvetica':
        return Paragraph(f"{RUPEE_SYMBOL} {amount_str}", styles['Normal'])
    else:
        return Paragraph(f"<font name='{RUPEE_FONT}'>{RUPEE_SYMBOL}</font> {amount_str}", styles['Normal'])

# --- DYNAMIC GENERATION FUNCTION ---

def generate_dynamic_payslip(employee_data, salary_data, pay_period, filename):
    """
    Generates a payslip PDF using provided employee and salary dictionaries.
    """
    doc = SimpleDocTemplate(filename, pagesize=letter,
                            leftMargin=0.5*inch, rightMargin=0.5*inch,
                            topMargin=0.5*inch, bottomMargin=0.5*inch)
    
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='Centered', alignment=1)) 
    story = []

    # --- 1. Header (Logo & CONFIDENTIAL) ---
    logo_path_full = os.path.join(app.config['UPLOAD_FOLDER'], LOGO_PATH)
    try:
        # Check if logo exists in the upload folder
        if os.path.exists(logo_path_full):
            logo = Image(logo_path_full, width=LOGO_WIDTH_INCH, height=LOGO_HEIGHT_INCH)
        else:
            logo = Paragraph("Logo Placeholder", styles['Normal'])
    except Exception as e:
        app.logger.error(f"Error loading logo for PDF: {e}")
        logo = Paragraph("Logo Placeholder", styles['Normal'])

    confidential_text = Paragraph("<font size='10' color='#696969'>CONFIDENTIAL</font>", styles['Normal'])

    header_data = [[logo, confidential_text]]
    header_table = Table(header_data, colWidths=[3.0*inch, 4.5*inch]) 
    
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
        ('ALIGN', (0, 0), (0, 0), 'LEFT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))

    story.append(header_table)
    story.append(Spacer(1, 0.1 * inch))

    # --- 2. Payslip Title ---
    story.append(Paragraph(f"<font size='14'><b>Payslip for {pay_period}</b></font>", styles['h2']))
    story.append(Spacer(1, 0.1 * inch))

    # --- 3. Employee Information Table ---
    employee_name = employee_data.get('employee_name', 'N/A')

    employee_info_cmds = BASE_TABLE_CMDS + [
        ('BACKGROUND', (0, 1), (-1, -1), colors.white), 
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(AERANCE_PINK)),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('SPAN', (0, 0), (3, 0)), 
        ('ALIGN', (0, 0), (0, 0), 'LEFT'),
    ]

    employee_info_data = [
        [Paragraph("<b>Employee Information</b>", styles['Normal']), "", "", ""], 
        ["Name", employee_name, "Paid days", employee_data.get('Paid days', 'N/A')],
        ["Staff Code", employee_data.get('employee_id', 'N/A'), "Department", employee_data.get('department', 'N/A')],
        ["Designation", employee_data.get('designation', 'N/A'), "Bank Account Number", employee_data.get('bank_account_number', 'N/A')],
        ["Bank Name", employee_data.get('bank_name', 'N/A'), "PAN Number", employee_data.get('pan_number', 'N/A')],
        ["Location", employee_data.get('work_location', 'N/A'), "", ""] 
    ]

    employee_info_table = Table(employee_info_data, colWidths=[1.5*inch, 2.5*inch, 1.5*inch, 2.0*inch])
    employee_info_table.setStyle(TableStyle(employee_info_cmds))
    story.append(employee_info_table)
    story.append(Spacer(1, 0.1 * inch))

    # --- 4. Earnings and Deductions Table ---
    earnings_deductions_cmds = BASE_TABLE_CMDS + [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(AERANCE_PINK)),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
    ]
    
    # Format all salary amounts
    formatted_earnings = {k: format_rupee(v, styles) for k, v in salary_data['Earnings'].items()}
    formatted_deductions = {k: format_rupee(v, styles) for k, v in salary_data['Deductions'].items()}
    
    earnings_deductions_data = [
        [Paragraph("<b>Earnings</b>", styles['Normal']), 
         Paragraph(f"<b>Amount (<font name='{RUPEE_FONT}'>{RUPEE_SYMBOL}</font>)</b>", styles['Normal']),
         Paragraph("<b>Deductions</b>", styles['Normal']), 
         Paragraph(f"<b>Amount (<font name='{RUPEE_FONT}'>{RUPEE_SYMBOL}</font>)</b>", styles['Normal'])],
        ["Basic", formatted_earnings['Basic'], "ESI Employee", formatted_deductions['ESI Employee']],
        ["House Rent Allowance", formatted_earnings['House Rent Allowance'], "ESI Employer", formatted_deductions['ESI Employer']],
        ["Statutory Bonus", formatted_earnings['Statutory Bonus'], "PT", formatted_deductions['PT']],
        ["Other Allowance", formatted_earnings['Other Allowance'], "PF Employee", formatted_deductions['PF Employee']],
        ["Incentives", formatted_earnings['Incentives'], "PF Employer", formatted_deductions['PF Employer']],
        ["Arrears", formatted_earnings['Arrears'], "TDS", formatted_deductions['TDS']],
        ["Transport Reimbursement", formatted_earnings['Transport Reimbursement'], "Other Deductions", formatted_deductions['Other Deductions']],
        ["Meal Card", formatted_earnings['Meal Card'], "", ""]
    ]
    
    earnings_deductions_table = Table(earnings_deductions_data, colWidths=[2.5*inch, 1.5*inch, 2.5*inch, 1.5*inch])
    earnings_deductions_table.setStyle(TableStyle(earnings_deductions_cmds))
    story.append(earnings_deductions_table)
    story.append(Spacer(1, 0.1 * inch))

    # --- 5. Summary Table ---
    gross_salary_amount = format_rupee(salary_data['Summary']['Gross Salary (A)'], styles)
    total_deductions_amount = format_rupee(salary_data['Summary']['Total Deductions (B)'], styles)
    net_salary_amount = format_rupee(salary_data['Summary']['Net Salary (A-B)'], styles)
    ctc_amount = format_rupee(salary_data['Summary']['CTC'], styles)

    summary_data = [
        [Paragraph("<b>Gross Salary (A)</b>", styles['Normal']), gross_salary_amount,
         Paragraph("<b>Total Deductions (B)</b>", styles['Normal']), total_deductions_amount],
        [Paragraph("<b>Net Salary (A-B)</b>", styles['Normal']), net_salary_amount,
         Paragraph("<b>CTC</b>", styles['Normal']), ctc_amount]
    ]

    summary_cmds = BASE_TABLE_CMDS + [
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(AERANCE_PINK)),
        ('TEXTCOLOR', (0, 0), (-1, -1), colors.white),
    ]

    summary_table = Table(summary_data, colWidths=[2.5*inch, 1.5*inch, 2.5*inch, 1.5*inch])
    summary_table.setStyle(TableStyle(summary_cmds))
    story.append(summary_table)

    # --- 6. Amount in Words ---
    net_salary_value = salary_data['Summary']['Net Salary (A-B)']
    try:
        amount_in_words_text = number_to_words_indian_rupees(net_salary_value)
    except Exception:
        amount_in_words_text = "ERROR IN CONVERSION"

    amount_in_words_data = [
        [Paragraph("<b>Net Amount payable in words:</b>", styles['Normal']), Paragraph(amount_in_words_text, styles['Normal'])]
    ]

    amount_in_words_cmds = BASE_TABLE_CMDS + [
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(AERANCE_PINK)),
        ('TEXTCOLOR', (0, 0), (-1, -1), colors.white),
        ('SPAN', (1, 0), (-1, 0)),
    ]

    amount_in_words_table = Table(amount_in_words_data, colWidths=[2.5*inch, 5.5*inch])
    amount_in_words_table.setStyle(TableStyle(amount_in_words_cmds))
    story.append(amount_in_words_table)

    # --- 7. Footer (CENTERED) ---
    story.append(Spacer(1, 0.5 * inch)) 
    footer_text_1 = "Aerance Technologies LLP"
    footer_text_2 = "994, 7<sup>th</sup> Cross, St. Mary's Road, NR Mohalla, Mysore 570007"
    footer_text_3 = "P: +91 999 777 2690 • E: info@aerance.com • W: www.aerance.com"

    story.append(Paragraph(f"<font size='10' color='{AERANCE_PINK}'><b>{footer_text_1}</b></font>", styles['Centered']))
    story.append(Paragraph(f"<font size='8'>{footer_text_2}</font>", styles['Centered']))
    story.append(Paragraph(f"<font size='8'>{footer_text_3}</font>", styles['Centered']))

    doc.build(story)

# --- Payslip Data Mapper ---

def map_excel_and_db_data(excel_row, db_employee_doc):
    """
    Transforms Excel salary data and MongoDB employee data into the dictionaries 
    required by the payslip generator, including calculations.
    """
    
    # --- Data Cleaning and Calculation ---
    
    # Use float() and .get() for safe access to Excel data
    try:
        base_salary_excel = float(excel_row.get('Salary', 0))
        incentives = float(excel_row.get('Incentives', 0))
        arrears = float(excel_row.get('Arrears', 0))
        # Assuming 'Deductions' column is the "Other Deductions" amount
        total_deductions_excel = float(excel_row.get('Deductions', 0)) 
        
        # NOTE: 'Total Salary' is often Gross - Deductions. We don't strictly need it 
        # but keep it in case it's used for reconciliation later.
        # total_salary_excel = float(excel_row.get('Total Salary', 0)) 

    except ValueError as e:
        app.logger.error(f"Non-numeric value found in salary data for employee {db_employee_doc.get('employee_id')}: {e}")
        raise ValueError("Invalid numerical data in Excel sheet.")

    # Static/Fixed Deductions (as inferred from user's provided script)
    PT = 200.00
    
    # Earnings Breakdown (Based on the 50% Basic, 40% HRA, 10% Other Allowance)
    basic = base_salary_excel * 0.50
    hra = basic * 0.40
    other_allowance = base_salary_excel - basic - hra
    
    # Gross Salary (A) Calculation: Sum of all component earnings
    gross_salary_a = basic + hra + other_allowance + incentives + arrears
    
    # Total Deductions (B): Sum of Excel-provided deductions + fixed deductions (PT)
    total_deductions_b = total_deductions_excel + PT
    
    # Net Salary (A-B) Calculation: Gross Salary - Total Deductions
    net_salary_a_b = gross_salary_a - total_deductions_b
    
    # --- 1. Employee Data Dictionary (from MongoDB) ---
    employee_data_dict = {
        "employee_name": db_employee_doc.get('employee_name', ''), # Using the combined name field
        "employee_id": db_employee_doc.get('employee_id', ''),
        "department": db_employee_doc.get('department', ''),
        "designation": db_employee_doc.get('designation', ''),
        "bank_account_number": db_employee_doc.get('bank_account_number', ''),
        "bank_name": db_employee_doc.get('bank_name', ''),
        "pan_number": db_employee_doc.get('pan_number', ''),
        "work_location": db_employee_doc.get('work_location', ''),
        "Paid days": db_employee_doc.get('Paid days', 30) # Default Paid days to 30
    }
    
    # --- 2. Salary Data Dictionary (from Excel + Calculations) ---
    salary_data_dict = {
        "Earnings": {
            "Basic": round(basic, 2),
            "House Rent Allowance": round(hra, 2),
            "Statutory Bonus": 0.00, 
            "Other Allowance": round(other_allowance, 2),
            "Incentives": round(incentives, 2),
            "Arrears": round(arrears, 2),
            "Transport Reimbursement": 0.00, 
            "Meal Card": 0.00 
        },
        "Deductions": {
            "ESI Employee": 0.00, 
            "ESI Employer": 0.00, 
            "PT": round(PT, 2), # Fixed Professional Tax
            "PF Employee": 0.00, 
            "PF Employer": 0.00, 
            "TDS": 0.00, 
            "Other Deductions": round(total_deductions_excel, 2), # Deduction amount from Excel
        },
        "Summary": {
            "Gross Salary (A)": round(gross_salary_a, 2),
            "Total Deductions (B)": round(total_deductions_b, 2),
            "Net Salary (A-B)": round(net_salary_a_b, 2),
            "CTC": round(base_salary_excel, 2) 
        }
    }
    
    return employee_data_dict, salary_data_dict

# --- API Route for Report Generation ---

@app.route('/api/generate_payslips', methods=['POST'])
@admin_required
def generate_payslips_from_excel():
    """
    Admin route to upload an Excel sheet, read salary data, fetch employee info from DB, 
    and generate PDF payslips.
    """
    if employees_collection is None:
        return jsonify({"error": "Database collection not available."}), 500

    tenant_id = request.current_user['tenant_id']
    
    if 'file' not in request.files or 'pay_period' not in request.form:
        return jsonify({'message': 'Missing file or pay_period data.'}), 400
        
    file = request.files['file']
    pay_period = request.form['pay_period']
    
    if file.filename == '':
        return jsonify({'message': 'No file selected for uploading'}), 400
        
    if not file.filename.endswith(('.xlsx', '.xls')):
        return jsonify({'message': 'Invalid file type. Only Excel files (.xlsx, .xls) are allowed.'}), 400

    # Create a unique temporary file name to prevent clashes
    temp_excel_filename = secure_filename(f"{tenant_id}_{uuid.uuid4().hex}_{file.filename}")
    temp_excel_path = os.path.join(app.config['UPLOAD_FOLDER'], temp_excel_filename)
    generated_filenames = []
    
    try:
        # 1. Save the uploaded Excel file temporarily
        file.save(temp_excel_path)
        app.logger.info(f"Tenant {tenant_id} uploaded Excel file: {temp_excel_filename}")

        # 2. Read the Excel file
        
        df = pd.read_excel(temp_excel_path, sheet_name=0).fillna(0)
        df.columns = df.columns.str.strip()
        
        # Expected Columns check
        expected_columns = ['Employee ID', 'Employee Name', 'Salary', 'Incentives', 'Arrears', 'Deductions', 'Total Salary']
        if not all(col in df.columns for col in expected_columns):
            missing = [col for col in expected_columns if col not in df.columns]
            raise KeyError(f"Missing required columns in Excel: {', '.join(missing)}")
        
        # 3. Process each row
        for index, row in df.iterrows():
            employee_id = str(row['Employee ID']).strip()
            
            # Retrieve employee details from MongoDB
            db_employee_doc = employees_collection.find_one({
                "tenant_id": tenant_id, 
                "employee_id": employee_id
            })
            
            if not db_employee_doc:
                app.logger.warning(f"Payslip generation skipped: Employee ID {employee_id} not found in DB for tenant {tenant_id}.")
                continue
                
            # Combine data and perform calculations
            employee_data, salary_data = map_excel_and_db_data(row, db_employee_doc)
            
            # Create output filename using employee details
            employee_name_clean = employee_data.get('employee_name', 'UNKNOWN').replace(' ', '_').replace('.', '')

            # 1. Define the full output path (PDF_OUTPUT_ROOT/pay_period)
            output_directory = os.path.join(app.config['PDF_OUTPUT_FOLDER'], pay_period)
            
            # 2. Create the folder if it does not exist
            # The 'exist_ok=True' parameter is crucial: it prevents an error if the directory already exists.
            try:
                os.makedirs(output_directory, exist_ok=True)
                print(f"Directory check successful. Target folder: {output_directory}")
            except OSError as e:
                print(f"Error creating directory {output_directory}: {e}")
                return            
            output_filename = secure_filename(f"{employee_name_clean}_{employee_id}_Payslip_{pay_period.replace(' ', '_')}.pdf")
            output_path = os.path.join(output_directory, output_filename)
            
            # Generate the PDF
            generate_dynamic_payslip(
                employee_data=employee_data, 
                salary_data=salary_data, 
                pay_period=pay_period,
                filename=output_path
            )
            generated_filenames.append(output_filename)
            app.logger.info(f"Generated payslip for: {employee_id} -> {output_filename}")

        if not generated_filenames:
            return jsonify({
                "message": "Processed Excel file, but no payslips were generated. Check if employee IDs match records in the database."
            }), 200

        return jsonify({
            "message": f"Successfully generated {len(generated_filenames)} payslips for the period {pay_period}.",
            "generated_files": generated_filenames,
            "download_endpoint": "/api/download_report/<filename>"
        }), 200

    except KeyError as e:
        app.logger.error(f"Excel column error for tenant {tenant_id}: {e}")
        return jsonify({"error": f"Required Excel column missing: {e}. Please ensure headers are correct."}), 400
    except ValueError as e:
        app.logger.error(f"Data conversion error for tenant {tenant_id}: {e}")
        return jsonify({"error": f"Data error in Excel: {e}"}), 400
    except Exception as e:
        app.logger.error(f"Error during payslip generation for tenant {tenant_id}: {e}")
        return jsonify({"error": f"An unexpected server error occurred: {e}"}), 500
    finally:
        # 4. Clean up the temporary Excel file
        if os.path.exists(temp_excel_path):
            os.remove(temp_excel_path)
            app.logger.info(f"Cleaned up temporary Excel file: {temp_excel_filename}")

def list_pay_period_folders(root_dir):
    """
    Lists all directory names found directly inside the specified root directory.
    
    Args:
        root_dir (str): The parent directory (PDF_OUTPUT_ROOT) to search in.
        
    Returns:
        list: A list of directory names.
    """
    if not os.path.exists(root_dir):
        print(f"Error: Root directory '{root_dir}' does not exist.")
        return []

    # Get all entries (files and directories)
    all_entries = os.listdir(root_dir)
    
    # Filter out only directories
    folders = [
        entry for entry in all_entries 
        if os.path.isdir(os.path.join(root_dir, entry))
    ]
    
    return folders            

@app.route('/api/folders', methods=['GET'])
@token_required
def get_pay_period_folders():
    """
    GET /api/folders
    Endpoint to list all subdirectories found directly inside the configured
    PDF_OUTPUT_ROOT folder.
    """
    print(f"Received request to list folders in: {PDF_OUTPUT_FOLDER}")
    
    # Call the existing function to get the list of folders
    folders = list_pay_period_folders(PDF_OUTPUT_FOLDER)
    
    if not folders and not os.path.exists(PDF_OUTPUT_FOLDER):
        # Handle the case where the root directory itself does not exist
        return jsonify({
            "status": "error",
            "message": f"The configured root directory '{PDF_OUTPUT_FOLDER}' does not exist on the server."
        }), 404
    
    if folders:
        # Return the list of folders with a success status
        return jsonify({
            "status": "success",
            "count": len(folders),
            "folders": folders
        }), 200
        
    # Handle the case where the directory exists but is empty of folders
    return jsonify({
        "status": "success",
        "count": 0,
        "message": f"No sub-folders found inside '{PDF_OUTPUT_FOLDER}'."
    }), 200  


def get_files_in_directory(folder_path,pay_period):
    """
    Lists all files (excluding subdirectories) present in the specified folder path.

    This is a normal, reusable function that relies only on the standard 'os' module.

    Args:
        folder_path: The absolute or relative path to the folder.

    Returns:
        A list of file names found in the folder. Returns an empty list 
        if the folder does not exist or if no files are found.
    """
    
    # Check if the folder exists and is a directory
    if not os.path.isdir(folder_path):
        # We don't print an error here, just return an empty list for clean function execution
        return []
        
    files_list = []
    
    # Iterate through every entry (file or folder) in the directory
    for entry in os.listdir(folder_path):
        # Create the full path to check if it's a file
        full_path = os.path.join(folder_path, entry)
        
        # Use os.path.isfile to include only actual files, ignoring subdirectories
        if os.path.isfile(full_path):
            # temp_var=f"{pay_period}//{entry}"
            temp_var=f"{entry}"
            files_list.append(temp_var)
            
    return files_list 

@app.route('/api/listpdfs', methods=['POST'])
@token_required
def get_pay_period_files():
    """
    GET /api/folders
    Endpoint to list all subdirectories found directly inside the configured
    PDF_OUTPUT_FOLDER folder.
    """


        
    data = request.get_json()

    # if 'pay_period' not in data['pay_period']:
    #     return jsonify({'message': 'Missing file or pay_period data.'}), 400

    pay_period = data['pay_period']

    PDF_OUTPUT_ROOT=os.path.join(app.config['PDF_OUTPUT_FOLDER'], pay_period)
    # Call the existing function to get the list of folders
    files = get_files_in_directory(PDF_OUTPUT_ROOT,pay_period)
    
    if not files and not os.path.exists(PDF_OUTPUT_ROOT):
        # Handle the case where the root directory itself does not exist
        return jsonify({
            "status": "error",
            "message": f"The configured root directory '{PDF_OUTPUT_ROOT}' does not exist on the server."
        }), 404
    
    if files:
        # Return the list of folders with a success status
        return jsonify({
            "status": "success",
            "count": len(files),
            "files": files,
            "pay_period":pay_period
        }), 200
        
    # Handle the case where the directory exists but is empty of folders
    return jsonify({
        "status": "success",
        "count": 0,
        "message": f"No sub-folders found inside '{PDF_OUTPUT_ROOT}'."
    }), 200                 
            
@app.route('/api/download_report/<filename>', methods=['POST'])
@token_required
def download_report(filename):
    """
    Serves the generated PDF payslips from a dynamic subfolder within the root.
    The POST request body must contain {"pay_period": "folder_name"}.
    """
    try:
        # 1. Get pay_period from the POST request JSON body
        data = request.get_json()
        pay_period = data.get('pay_period')

        if not pay_period:
             return jsonify({'message': 'Missing "pay_period" field in JSON body.'}), 400

        print(f"Attempting to download file '{filename}' from subfolder '{pay_period}'")
        
        # 2. Secure the filename to prevent path traversal
        safe_filename = secure_filename(filename)
        if safe_filename != filename:
            return jsonify({"message": "Invalid filename provided."}), 400
            
        # 3. CORRECT PATH CONSTRUCTION: Join the root folder with the dynamic pay_period folder
        root_folder = app.config['PDF_OUTPUT_FOLDER'] # E.g., "PDF_OUTPUT_FOLDER"
        
        # This correctly creates the full path: "PDF_OUTPUT_FOLDER/pay_period_name"
        directory_to_serve = os.path.join(root_folder, pay_period)
        
        print(f"Serving from directory: {directory_to_serve}")

        # 4. Use send_from_directory to serve the file
        # It takes the directory path and the safe filename.
        return send_from_directory(directory_to_serve, safe_filename, as_attachment=True)
        
    except FileNotFoundError:
        # This occurs if the full path (directory/file) doesn't exist
        return jsonify({"message": f"File '{filename}' not found in folder '{pay_period}'."}), 404
    except Exception as e:
        # Catch errors like missing JSON data or other runtime issues
        print(f"Download Error: {e}")
        return jsonify({"message": f"An unexpected error occurred: {str(e)}"}), 500


if __name__ == '__main__':
    # Using '0.0.0.0' makes the server accessible externally (e.g., from the frontend container)
    app.run(debug=True, host='0.0.0.0', port=5000)