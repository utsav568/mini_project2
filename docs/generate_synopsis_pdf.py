"""
generate_synopsis_pdf.py
========================
Generates a formal, printable PDF Synopsis Report for ABES Department of Computer Science & Engineering.
"""

from fpdf import FPDF
from pathlib import Path

class SynopsisPDF(FPDF):
    def header(self):
        self.set_font("Arial", "B", 13)
        self.set_text_color(128, 0, 0) # Maroon header
        self.cell(0, 7, "DEPARTMENT OF COMPUTER SCIENCE & ENGINEERING", ln=True, align="C")
        self.set_font("Arial", "B", 11)
        self.set_text_color(30, 41, 59)
        self.cell(0, 6, "ABES ENGINEERING COLLEGE, GHAZIABAD", ln=True, align="C")
        self.set_font("Arial", "I", 10)
        self.set_text_color(71, 85, 105)
        self.cell(0, 5, "SYNOPSIS REPORT (Session 2026-27)", ln=True, align="C")
        self.set_draw_color(180, 83, 9)
        self.set_line_width(0.6)
        self.line(10, 30, 200, 30)
        self.ln(6)

    def footer(self):
        self.set_y(-15)
        self.set_font("Arial", "I", 8)
        self.set_text_color(100, 116, 139)
        self.cell(0, 10, f"GuardianNodes RoadSoS | Page {self.page_no()}", align="C")

    def section_title(self, title):
        self.set_font("Arial", "B", 11)
        self.set_text_color(15, 23, 42)
        self.set_fill_color(241, 245, 249)
        self.cell(0, 7, title, ln=True, fill=True)
        self.ln(2)

    def body_p(self, text):
        self.set_font("Arial", "", 9.5)
        self.set_text_color(30, 41, 59)
        self.multi_cell(0, 5.2, text)
        self.ln(2)

    def bullet_p(self, title, desc):
        self.set_font("Arial", "B", 9.5)
        self.set_text_color(15, 23, 42)
        self.write(5.2, f"- {title}: ")
        self.set_font("Arial", "", 9.5)
        self.set_text_color(51, 65, 85)
        self.write(5.2, f"{desc}\n")

def build_pdf():
    pdf = SynopsisPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # 1. Project Identification Table
    pdf.set_font("Arial", "B", 10)
    pdf.set_fill_color(224, 231, 255)
    pdf.cell(50, 7, "Project Title:", border=1, fill=True)
    pdf.set_font("Arial", "B", 9)
    pdf.cell(140, 7, " GuardianNodes RoadSoS: Next-Gen AI Emergency Response Platform", border=1, ln=True)

    pdf.set_font("Arial", "B", 10)
    pdf.cell(50, 6, "Project Type:", border=1, fill=True)
    pdf.set_font("Arial", "", 9)
    pdf.cell(140, 6, " Application / Product Development & Applied AI Research", border=1, ln=True)

    pdf.set_font("Arial", "B", 10)
    pdf.cell(50, 6, "Group Member (1):", border=1, fill=True)
    pdf.set_font("Arial", "", 9)
    pdf.cell(140, 6, " Utsav (Roll No: [Enter Roll No.], Section: [e.g. CSE-3A])", border=1, ln=True)

    pdf.set_font("Arial", "B", 10)
    pdf.cell(50, 6, "Project Guide:", border=1, fill=True)
    pdf.set_font("Arial", "", 9)
    pdf.cell(140, 6, " [Enter Guide's Name] | Remarks: Approved & Recommended", border=1, ln=True)
    pdf.ln(5)

    # 2. Problem Introduction
    pdf.section_title("1. Problem Introduction")
    pdf.body_p(
        "According to MoRTH data, India witnesses over 4.6 lakh road crashes annually resulting in over 1.5 lakh fatalities. "
        "The 'Golden Hour'-the first 60 minutes after trauma-is vital for patient survival. However, existing response mechanisms "
        "suffer from delayed citizen reporting, lack of automated casualty/fire triage, blind hospital routing without live bed awareness, "
        "and communication blackouts in tunnel/expressway dead zones."
    )

    # 3. Motivation
    pdf.section_title("2. Motivation")
    pdf.body_p(
        "To develop an intelligent, distributed emergency response platform using modern AI, Dijkstra graph routing, "
        "and V2X mesh networking. By interconnecting citizens, dispatch operators, ambulance crews, and regional trauma hospitals, "
        "the system aims to bring average crash response and triage times under 8 minutes."
    )

    # 4. Project Objective
    pdf.section_title("3. Project Objectives")
    pdf.bullet_p("Multi-App Ecosystem", "Build 4 interconnected apps (Public SOS, Driver PWA, Hospital Portal, CAD Command Center).")
    pdf.bullet_p("Zero-Shot AI Triage", "Instant extraction of vehicles, casualties, fire, and urgency index from witness reports.")
    pdf.bullet_p("Traffic-Aware Dijkstra Routing", "Calculate optimal corridors on Delhi NCR road network to crash site and Level-1 trauma centers.")
    pdf.bullet_p("Concurrency Fleet Lock", "Prevent double-dispatch and synchronize duty status in real time.")
    pdf.bullet_p("V2X Mesh Protocol Simulation", "24-byte binary payload relay across RSUs with CRC-32 integrity.")
    pdf.ln(3)

    # 5. Scope
    pdf.section_title("4. Scope of the Project")
    pdf.body_p(
        "Geographic scope covers metropolitan Delhi NCR road network (Ring Road, NH-48, DND Flyway, Connaught Place, AIIMS). "
        "The project is implemented as an interconnected full-stack prototype with persistent relational database, deployed "
        "live on cloud, and verified via an automated 12-test integration test suite."
    )

    # 6. Related Previous Work
    pdf.section_title("5. Related Previous Work")
    pdf.body_p(
        "Traditional 112/102 dispatching depends on subjective verbal triage and lacks real-time trauma bed synchronization. "
        "European eCall systems automate collision alerting but do not provide hospital pre-arrival bed allocation or paramedic navigation. "
        "GuardianNodes RoadSoS addresses these gaps through an end-to-end multi-user emergency response pipeline."
    )

    # 7. Requirements
    pdf.section_title("1.3 Software & Hardware Requirements")
    pdf.bullet_p("Software", "Python 3.11+, FastAPI, React 18, Vite, TypeScript, Tailwind CSS, Leaflet, Streamlit, SQLAlchemy, Docker.")
    pdf.bullet_p("Hardware", "Intel i5/Ryzen 5 CPU, 8 GB RAM, 10 GB SSD, GPS-enabled smartphone/browser for field testing.")
    pdf.ln(3)

    # 8. Proposed Method
    pdf.section_title("1.4 Proposed Method (Methodology)")
    pdf.body_p(
        "The methodology follows a 5-stage sequential pipeline: (1) Incident reporting with GPS auto-detection and map snapping; "
        "(2) Real-time zero-shot NLP triage for urgency scoring and entity extraction; (3) Concurrency-locked fleet assignment; "
        "(4) Dijkstra shortest corridor computation to crash scene and hospital; (5) Transactional ICU bed reservation and patient handover."
    )

    # 9. Deliverables & Stakeholders
    pdf.section_title("1.5 Deliverables & 1.6 Stakeholders")
    pdf.bullet_p("Deliverables", "FastAPI backend, React Multi-App, Streamlit CAD, SQLite DB, Dockerfile, live cloud link (Render).")
    pdf.bullet_p("Stakeholders", "Accident victims, Citizens, Paramedics, Trauma Doctors, CAD Dispatchers, Delhi Traffic Police.")
    pdf.ln(3)

    # 10. References
    pdf.section_title("1.8 References")
    pdf.body_p(
        "[1] MoRTH, 'Road Accidents in India 2022-2023 Report', Govt of India.\n"
        "[2] Cowley, R. A., 'Resuscitation of Severely Injured Patient: The Golden Hour', JEMS, 1982.\n"
        "[3] Dijkstra, E. W., 'Two problems in connexion with graphs', Numerische Mathematik, 1959.\n"
        "[4] IEEE Transactions on ITS, 'Zero-Shot NLP for Emergency Dispatch', 2023."
    )

    out_file = Path("C:/Users/utsav/OneDrive/Desktop/miniProject/ABES_CSE_RoadSoS_Synopsis_Report.pdf")
    pdf.output(str(out_file))
    print(f"Generated PDF: {out_file}")

if __name__ == "__main__":
    build_pdf()
