import random
import sqlite3
from datetime import date, timedelta

FIRST_NAMES = [
    "Aarav", "Ananya", "Rohan", "Priya", "Karthik", "Divya", "Vikram", "Sneha",
    "Aditya", "Meera", "Rahul", "Pooja", "Siddharth", "Kavya", "Nikhil", "Nandini",
    "Arjun", "Shreya", "Varun", "Ishita", "Pranav", "Aishwarya", "Harsha", "Deepika"
]
LAST_NAMES = [
    "Sharma", "Verma", "Reddy", "Nair", "Patel", "Rao", "Iyer", "Kumar",
    "Kulkarni", "Joshi", "Shetty", "Menon", "Gupta", "Singh", "Bhat", "Desai"
]
DEPARTMENTS = ["CSE", "ECE", "Mechanical", "Civil", "EEE"]
LOCATIONS = [
    ("Bengaluru", "Karnataka"), ("Mysuru", "Karnataka"), ("Hyderabad", "Telangana"),
    ("Chennai", "Tamil Nadu"), ("Mumbai", "Maharashtra"), ("Pune", "Maharashtra"),
    ("Delhi", "Delhi"), ("Kochi", "Kerala"), ("Kolkata", "West Bengal"), ("Jaipur", "Rajasthan")
]


def compute_grade(marks: float) -> str:
    if marks >= 90:
        return "A+"
    elif marks >= 80:
        return "A"
    elif marks >= 70:
        return "B"
    elif marks >= 60:
        return "C"
    elif marks >= 50:
        return "D"
    return "F"


def seed_1000_students(db_path: str = "student_management.db") -> None:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS students (
            student_id INTEGER PRIMARY KEY,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            age INTEGER NOT NULL,
            gender TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            phone_number TEXT NOT NULL,
            department TEXT NOT NULL,
            course TEXT NOT NULL,
            semester INTEGER NOT NULL,
            city TEXT NOT NULL,
            state TEXT NOT NULL,
            admission_date TEXT NOT NULL,
            attendance_percentage REAL NOT NULL,
            marks REAL NOT NULL,
            grade TEXT NOT NULL,
            scholarship_status TEXT NOT NULL,
            placement_status TEXT NOT NULL
        );
    """)

    cur.execute("SELECT COALESCE(MAX(student_id), 0) FROM students;")
    start_id = cur.fetchone()[0] + 1

    records = []
    base_date = date(2021, 8, 1)

    for sid in range(start_id, 1001):
        fname = random.choice(FIRST_NAMES)
        lname = random.choice(LAST_NAMES)
        age = random.randint(18, 23)
        gender = random.choice(["Male", "Female"])
        email = f"{fname.lower()}.{lname.lower()}{sid}@pesu-demo.edu.in"
        phone = f"9{random.randint(100000000, 999999999)}"
        dept = random.choice(DEPARTMENTS)
        course = "B.Tech"
        semester = random.randint(1, 8)
        city, state = random.choice(LOCATIONS)
        adm_date = (base_date + timedelta(days=random.randint(0, 1100))).isoformat()
        attendance = round(random.uniform(62.0, 99.5), 1)
        marks = round(random.uniform(45.0, 98.5), 1)
        grade = compute_grade(marks)
        scholarship = "Yes" if marks >= 85.0 and attendance >= 85.0 else "No"
        placement = "Placed" if semester >= 7 and marks >= 70.0 and random.random() > 0.35 else "Not Placed"

        records.append((
            sid, fname, lname, age, gender, email, phone, dept, course,
            semester, city, state, adm_date, attendance, marks, grade,
            scholarship, placement
        ))

    cur.executemany(
        """
        INSERT INTO students (
            student_id, first_name, last_name, age, gender, email, phone_number,
            department, course, semester, city, state, admission_date,
            attendance_percentage, marks, grade, scholarship_status, placement_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        records,
    )
    conn.commit()

    cur.execute("SELECT COUNT(*) FROM students;")
    print("Total students in DB:", cur.fetchone()[0])
    conn.close()


if __name__ == "__main__":
    seed_1000_students()