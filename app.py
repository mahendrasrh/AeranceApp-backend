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
from bson.objectid import ObjectId # Import for handling MongoDB IDs
from bson.json_util import dumps # Import for proper JSON serialization of ObjectId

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
CORS(app)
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


# Upload configuration (for employee documents/photos)
UPLOAD_FOLDER = 'uploads'
if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024
# Allow common document and image extensions
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'pdf', 'doc', 'docx'} 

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
    
    # Required fields based on user's schema (Staff Code, Name, Designation, Dept, Bank, PAN)
    required_fields = ['first_name', 'last_name', 'designation', 'department', 'employee_id', 'bank_account_number', 'pan_number']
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
                    "employee_id", "first_name", "last_name", 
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

if __name__ == '__main__':
    # Using '0.0.0.0' makes the server accessible externally (e.g., from the frontend container)
    app.run(debug=True, host='0.0.0.0', port=5000)