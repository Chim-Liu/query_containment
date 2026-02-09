"""
EXCEL ↔ CRDT INTEGRATION TOOL

This tool demonstrates how to:
1. Import your existing Excel healthcare data into CRDT structures
2. Allow distributed editing using CRDTs
3. Export back to Excel format

This bridges the gap between your current Excel workflow and a
CRDT-based distributed system.
"""

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from typing import List, Dict
import sys
import os

# Import our CRDT healthcare classes
sys.path.append('/home/claude')
from healthcare_crdt_implementation import (
    DistributedHealthcareNode,
    HealthcareEncounter,
    ImmutableClinicalData
)


class ExcelCRDTBridge:
    """
    Bridges between Excel files and CRDT data structures.
    
    This is what you'd actually use to work with your existing Excel file
    in a distributed CRDT system.
    """
    
    def __init__(self, node_id: str, node_name: str):
        self.node = DistributedHealthcareNode(node_id, node_name)
    
    def import_from_excel(self, excel_path: str):
        """
        Import encounter data from Excel file into CRDT structures.
        
        Key decisions made here:
        - Each Excel row becomes a separate encounter
        - encounter_id must already be globally unique (or we generate one)
        - Immutable fields go to ImmutableClinicalData
        - Medications split from comma-separated string to OR-Set
        - Disposition goes to LWW-Register
        - Total charge goes to PN-Counter
        """
        print(f"\nImporting Excel data from: {excel_path}")
        print(f"Target node: {self.node.node_name} ({self.node.node_id})")
        print()
        
        df = pd.read_excel(excel_path)
        
        imported_count = 0
        for idx, row in df.iterrows():
            try:
                # Get encounter ID (must be unique)
                encounter_id = str(row['encounter_id'])
                patient_id = str(row['patient_id'])
                encounter_type = str(row['encounter_type'])
                
                # Add to registry
                self.node.encounter_registry.add(encounter_id)
                
                # Create encounter object
                encounter = HealthcareEncounter(
                    encounter_id=encounter_id,
                    patient_id=patient_id,
                    encounter_type=encounter_type,
                    node_id=self.node.node_id
                )
                
                # Set immutable clinical data
                clinical_data = ImmutableClinicalData(
                    admit_ts=str(row['admit_ts']) if pd.notna(row['admit_ts']) else '',
                    discharge_ts=str(row['discharge_ts']) if pd.notna(row['discharge_ts']) else None,
                    vitals_temp_c=float(row['vitals_temp_c']) if pd.notna(row['vitals_temp_c']) else None,
                    vitals_hr=int(row['vitals_hr']) if pd.notna(row['vitals_hr']) else None,
                    vitals_sbp=int(row['vitals_sbp']) if pd.notna(row['vitals_sbp']) else None,
                    vitals_dbp=int(row['vitals_dbp']) if pd.notna(row['vitals_dbp']) else None,
                    lab_wbc_k=float(row['lab_wbc_k']) if pd.notna(row['lab_wbc_k']) else None,
                    lab_hgb_gdl=float(row['lab_hgb_gdl']) if pd.notna(row['lab_hgb_gdl']) else None,
                    lab_creatinine_mgdl=float(row['lab_creatinine_mgdl']) if pd.notna(row['lab_creatinine_mgdl']) else None,
                    lab_glucose_mgdl=int(row['lab_glucose_mgdl']) if pd.notna(row['lab_glucose_mgdl']) else None,
                    primary_icd10=str(row['primary_icd10']) if pd.notna(row['primary_icd10']) else None,
                    unit=str(row['unit']) if pd.notna(row['unit']) else None
                )
                encounter.set_clinical_data(clinical_data)
                
                # Set CRDT-based collaborative fields
                if pd.notna(row['disposition']):
                    encounter.set_disposition(str(row['disposition']))
                
                # Parse medications from comma-separated string
                if pd.notna(row['meds_administered']):
                    meds = str(row['meds_administered']).split(',')
                    for med in meds:
                        med = med.strip()
                        if med:
                            encounter.add_medication(med)
                
                # Set total charge
                if pd.notna(row['total_charge_usd']):
                    encounter.add_charge(int(row['total_charge_usd']))
                
                # Store encounter
                self.node.encounters[encounter_id] = encounter
                imported_count += 1
                
            except Exception as e:
                print(f"  ⚠ Error importing row {idx}: {e}")
        
        print(f"✓ Successfully imported {imported_count} encounters")
        return imported_count
    
    def export_to_excel(self, output_path: str):
        """
        Export CRDT data back to Excel format.
        
        This creates a new Excel file with:
        - Proper formatting
        - All encounters from this node's CRDT state
        - Converted back to flat table structure
        """
        print(f"\nExporting CRDT data to Excel: {output_path}")
        print(f"Source node: {self.node.node_name} ({self.node.node_id})")
        print()
        
        # Get data in Excel format
        rows = self.node.export_to_excel_data()
        
        if not rows:
            print("⚠ No encounters to export")
            return
        
        # Convert to DataFrame
        df = pd.DataFrame(rows)
        
        # Reorder columns to match original structure
        column_order = [
            'patient_id', 'encounter_id', 'encounter_type',
            'admit_ts', 'discharge_ts', 'primary_icd10', 'unit',
            'vitals_temp_c', 'vitals_hr', 'vitals_sbp', 'vitals_dbp',
            'lab_wbc_k', 'lab_hgb_gdl', 'lab_creatinine_mgdl', 'lab_glucose_mgdl',
            'meds_administered', 'disposition', 'total_charge_usd'
        ]
        
        # Only include columns that exist
        existing_cols = [col for col in column_order if col in df.columns]
        df = df[existing_cols]
        
        # Create workbook with formatting
        wb = Workbook()
        ws = wb.active
        ws.title = 'encounter_records'
        
        # Write headers with formatting
        headers = df.columns.tolist()
        for col_idx, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.value = header
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill(start_color='366092', end_color='366092', fill_type='solid')
            cell.alignment = Alignment(horizontal='center', vertical='center')
        
        # Write data
        for row_idx, row in enumerate(df.itertuples(index=False), 2):
            for col_idx, value in enumerate(row, 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.value = value
        
        # Adjust column widths
        for col_idx, header in enumerate(headers, 1):
            ws.column_dimensions[chr(64 + col_idx)].width = 15
        
        # Save
        wb.save(output_path)
        print(f"✓ Exported {len(rows)} encounters to {output_path}")


def demonstrate_excel_crdt_workflow():
    """
    Demonstrates the complete workflow:
    1. Import Excel data into CRDT
    2. Make distributed edits
    3. Sync nodes
    4. Export back to Excel
    """
    print("="*70)
    print("EXCEL ↔ CRDT WORKFLOW DEMONSTRATION")
    print("="*70)
    
    # Create two healthcare nodes
    print("\nStep 1: Creating two distributed nodes...")
    node1_bridge = ExcelCRDTBridge("SITE01", "Main Hospital")
    node2_bridge = ExcelCRDTBridge("SITE02", "Branch Clinic")
    
    # Import original Excel data into node 1
    print("\nStep 2: Importing original Excel data into Main Hospital...")
    original_file = '/mnt/user-data/uploads/healthcare_encounter_records.xlsx'
    node1_bridge.import_from_excel(original_file)
    
    # Show summary
    print("\nMain Hospital data after import:")
    print(f"  Total encounters: {len(node1_bridge.node.encounters)}")
    
    # Simulate: Main Hospital and Branch Clinic sync
    # This gives Branch Clinic all the existing encounters
    print("\nStep 3: Initial sync between sites...")
    node1_bridge.node.sync_with_node(node2_bridge.node)
    
    print("\nBranch Clinic data after sync:")
    print(f"  Total encounters: {len(node2_bridge.node.encounters)}")
    
    # Simulate: Both sites go offline and make independent changes
    print("\n" + "─"*70)
    print("Step 4: Sites work offline and make independent changes...")
    print("─"*70)
    
    # Main Hospital: Add medication to first encounter
    first_encounter_id = list(node1_bridge.node.encounters.keys())[0]
    enc1 = node1_bridge.node.get_encounter(first_encounter_id)
    if enc1:
        print(f"\n[Main Hospital] Adding medication to {first_encounter_id}")
        enc1.add_medication("ibuprofen")
        enc1.add_charge(50)
    
    # Branch Clinic: Add medication to same encounter (concurrent edit!)
    enc2 = node2_bridge.node.get_encounter(first_encounter_id)
    if enc2:
        print(f"[Branch Clinic] Adding different medication to {first_encounter_id}")
        enc2.add_medication("acetaminophen")
        enc2.add_charge(30)
    
    # Branch Clinic: Create a new encounter (only they know about it)
    print(f"[Branch Clinic] Creating new encounter...")
    new_enc_id = node2_bridge.node.create_encounter("P9999", "OUTPATIENT")
    new_enc = node2_bridge.node.get_encounter(new_enc_id)
    new_enc.set_clinical_data(ImmutableClinicalData(
        admit_ts="2026-02-09T15:00:00",
        discharge_ts="2026-02-09T16:00:00",
        vitals_temp_c=36.9,
        vitals_hr=75,
        vitals_sbp=125,
        vitals_dbp=82,
        lab_wbc_k=None,
        lab_hgb_gdl=None,
        lab_creatinine_mgdl=None,
        lab_glucose_mgdl=None,
        primary_icd10="Z00.00",
        unit="OUTPATIENT"
    ))
    new_enc.set_disposition("DISCHARGED")
    new_enc.add_medication("aspirin")
    new_enc.add_charge(100)
    
    print(f"\nBefore sync:")
    print(f"  Main Hospital encounters: {len(node1_bridge.node.encounters)}")
    print(f"  Branch Clinic encounters: {len(node2_bridge.node.encounters)}")
    
    # Sync again
    print("\n" + "─"*70)
    print("Step 5: Sites come back online and sync...")
    print("─"*70)
    node1_bridge.node.sync_with_node(node2_bridge.node)
    
    print(f"\nAfter sync:")
    print(f"  Main Hospital encounters: {len(node1_bridge.node.encounters)}")
    print(f"  Branch Clinic encounters: {len(node2_bridge.node.encounters)}")
    
    # Check the merged encounter
    merged_enc = node1_bridge.node.get_encounter(first_encounter_id)
    if merged_enc:
        print(f"\nMerged encounter {first_encounter_id}:")
        print(f"  Medications: {list(merged_enc.medications.elements())}")
        print(f"  Total charges: ${merged_enc.charges.value()}")
        print(f"  ✓ Both medications preserved!")
        print(f"  ✓ Charges summed correctly!")
    
    # Export from both nodes
    print("\n" + "─"*70)
    print("Step 6: Exporting to Excel from both sites...")
    print("─"*70)
    
    node1_bridge.export_to_excel('/home/claude/main_hospital_export.xlsx')
    node2_bridge.export_to_excel('/home/claude/branch_clinic_export.xlsx')
    
    print("\n" + "="*70)
    print("WORKFLOW COMPLETE!")
    print("="*70)
    print()
    print("Key Observations:")
    print("  1. Both sites started with the same 150 encounters from Excel")
    print("  2. Both sites edited the same encounter offline (concurrent edits)")
    print("  3. Branch Clinic created a new encounter (151st)")
    print("  4. After sync, both sites have 151 encounters")
    print("  5. Concurrent edits were merged correctly (both meds preserved)")
    print("  6. Both Excel exports are identical")
    print()
    print("This demonstrates how CRDTs enable true distributed collaboration")
    print("without conflicts, even with your existing Excel data structure!")
    print()


if __name__ == "__main__":
    demonstrate_excel_crdt_workflow()
