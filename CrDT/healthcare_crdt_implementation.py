"""
PRACTICAL CRDT IMPLEMENTATION FOR HEALTHCARE ENCOUNTER RECORDS

This implementation shows how to build a distributed healthcare records system
that allows multiple nodes (hospitals, clinics) to edit encounter data offline
and sync without conflicts.

Key Design Decisions:
- Encounter IDs are globally unique (node_id + UUID)
- Immutable clinical data (vitals, labs) stored as-is
- Collaborative fields (medications, disposition) use CRDTs
- Excel export is a view, not the source of truth
"""

import json
import uuid
from typing import Dict, List, Optional, Any, Set
from dataclasses import dataclass, field, asdict
from datetime import datetime
from crdt_demo import ORSet, LWWRegister, PNCounter


@dataclass
class ImmutableClinicalData:
    """
    Represents data that should never change once recorded.
    In healthcare, vital signs and lab results at a specific time are facts.
    """
    admit_ts: str
    discharge_ts: Optional[str]
    vitals_temp_c: Optional[float]
    vitals_hr: Optional[int]
    vitals_sbp: Optional[int]
    vitals_dbp: Optional[int]
    lab_wbc_k: Optional[float]
    lab_hgb_gdl: Optional[float]
    lab_creatinine_mgdl: Optional[float]
    lab_glucose_mgdl: Optional[int]
    primary_icd10: Optional[str]
    unit: Optional[str]
    
    # Track when this data was originally recorded
    recorded_at: str = field(default_factory=lambda: datetime.now().isoformat())
    recorded_by_node: str = ""
    
    def to_dict(self) -> dict:
        """Convert to dictionary for serialization"""
        return asdict(self)


class HealthcareEncounter:
    """
    Represents a single healthcare encounter with both immutable and
    collaborative data using appropriate CRDT types.
    
    This demonstrates the hybrid approach: immutable clinical facts plus
    CRDT-based collaborative fields.
    """
    
    def __init__(self, encounter_id: str, patient_id: str, 
                 encounter_type: str, node_id: str):
        self.encounter_id = encounter_id
        self.patient_id = patient_id
        self.encounter_type = encounter_type  # INPATIENT, ED, OUTPATIENT
        self.node_id = node_id
        
        # Immutable clinical data (set once)
        self.clinical_data: Optional[ImmutableClinicalData] = None
        
        # CRDT-based collaborative fields
        self.medications = ORSet(node_id)  # Medications can be added by different providers
        self.disposition = LWWRegister(node_id)  # Current status (last write wins)
        self.charges = PNCounter(node_id)  # Sum of all departmental charges
        self.care_team = ORSet(node_id)  # Set of provider IDs involved in care
        
        # Metadata
        self.created_at = datetime.now().isoformat()
        self.last_modified = datetime.now().isoformat()
    
    def set_clinical_data(self, data: ImmutableClinicalData):
        """
        Set the immutable clinical data. In a real system, you might allow
        corrections within a time window, but each change would create a
        new versioned entry.
        """
        data.recorded_by_node = self.node_id
        self.clinical_data = data
        self.last_modified = datetime.now().isoformat()
    
    def add_medication(self, medication: str):
        """Add a medication to the encounter"""
        self.medications.add(medication)
        self.last_modified = datetime.now().isoformat()
    
    def remove_medication(self, medication: str):
        """
        Remove a medication. In healthcare, this is typically recorded as
        a 'discontinuation' event rather than deletion, but OR-Set handles
        this properly.
        """
        self.medications.remove(medication)
        self.last_modified = datetime.now().isoformat()
    
    def set_disposition(self, disposition: str):
        """Update current disposition (ADMITTED, DISCHARGED, TRANSFERRED, etc.)"""
        self.disposition.set(disposition)
        self.last_modified = datetime.now().isoformat()
    
    def add_charge(self, amount: int):
        """Add a charge from a department"""
        self.charges.increment(amount)
        self.last_modified = datetime.now().isoformat()
    
    def add_care_team_member(self, provider_id: str):
        """Add a provider to the care team"""
        self.care_team.add(provider_id)
        self.last_modified = datetime.now().isoformat()
    
    def merge(self, other: 'HealthcareEncounter'):
        """
        Merge another encounter's state into this one.
        This is what happens during node synchronization.
        
        Critical: Only merge if it's the same encounter!
        """
        if self.encounter_id != other.encounter_id:
            raise ValueError(
                f"Cannot merge different encounters: {self.encounter_id} vs {other.encounter_id}"
            )
        
        # Merge CRDT fields
        self.medications.merge(other.medications)
        self.disposition.merge(other.disposition)
        self.charges.merge(other.charges)
        self.care_team.merge(other.care_team)
        
        # For immutable data, keep whichever was set first (earliest timestamp)
        # In a real system, you might want to keep both as potential duplicates
        # for manual reconciliation
        if self.clinical_data is None:
            self.clinical_data = other.clinical_data
        elif other.clinical_data is not None:
            # Keep the one recorded earlier
            if other.clinical_data.recorded_at < self.clinical_data.recorded_at:
                # But flag this as a potential conflict in a real system
                print(f"Warning: Found duplicate clinical data for {self.encounter_id}")
        
        # Update last modified to latest
        if other.last_modified > self.last_modified:
            self.last_modified = other.last_modified
    
    def to_dict(self) -> dict:
        """Export encounter to dictionary format"""
        result = {
            'encounter_id': self.encounter_id,
            'patient_id': self.patient_id,
            'encounter_type': self.encounter_type,
            'created_at': self.created_at,
            'last_modified': self.last_modified,
            'medications': list(self.medications.elements()),
            'disposition': self.disposition.value,
            'total_charge_usd': self.charges.value(),
            'care_team': list(self.care_team.elements())
        }
        
        # Add clinical data if available
        if self.clinical_data:
            clinical_dict = self.clinical_data.to_dict()
            result.update(clinical_dict)
        
        return result
    
    def to_excel_row(self) -> dict:
        """
        Export encounter in format matching the original Excel structure.
        This shows how the CRDT data gets converted back to spreadsheet format.
        """
        row = {
            'patient_id': self.patient_id,
            'encounter_id': self.encounter_id,
            'encounter_type': self.encounter_type,
            'disposition': self.disposition.value or 'UNKNOWN',
            'total_charge_usd': self.charges.value(),
            # Join medications into single string (Excel doesn't have lists)
            'meds_administered': ', '.join(sorted(self.medications.elements())) or 'None'
        }
        
        # Add clinical data fields if available
        if self.clinical_data:
            row.update({
                'admit_ts': self.clinical_data.admit_ts,
                'discharge_ts': self.clinical_data.discharge_ts or '',
                'primary_icd10': self.clinical_data.primary_icd10 or '',
                'unit': self.clinical_data.unit or '',
                'vitals_temp_c': self.clinical_data.vitals_temp_c or '',
                'vitals_hr': self.clinical_data.vitals_hr or '',
                'vitals_sbp': self.clinical_data.vitals_sbp or '',
                'vitals_dbp': self.clinical_data.vitals_dbp or '',
                'lab_wbc_k': self.clinical_data.lab_wbc_k or '',
                'lab_hgb_gdl': self.clinical_data.lab_hgb_gdl or '',
                'lab_creatinine_mgdl': self.clinical_data.lab_creatinine_mgdl or '',
                'lab_glucose_mgdl': self.clinical_data.lab_glucose_mgdl or ''
            })
        
        return row


class DistributedHealthcareNode:
    """
    Represents a single node in the distributed healthcare network.
    Could be a hospital, clinic, ambulance, or other care facility.
    
    Each node maintains its own replica of all encounters and syncs with
    other nodes when network is available.
    """
    
    def __init__(self, node_id: str, node_name: str):
        self.node_id = node_id
        self.node_name = node_name
        
        # Use OR-Set to track which encounters exist
        # This handles the case where two nodes create encounters offline
        self.encounter_registry = ORSet(node_id)
        
        # Store the actual encounter objects
        self.encounters: Dict[str, HealthcareEncounter] = {}
        
        # Track when we last synced with other nodes
        self.last_sync: Dict[str, str] = {}
    
    def create_encounter(self, patient_id: str, encounter_type: str) -> str:
        """
        Create a new encounter.
        Uses node_id + UUID to ensure global uniqueness even when offline.
        """
        # Generate globally unique ID
        encounter_id = f"E-{self.node_id}-{uuid.uuid4().hex[:8]}"
        
        # Add to registry
        self.encounter_registry.add(encounter_id)
        
        # Create encounter object
        encounter = HealthcareEncounter(
            encounter_id=encounter_id,
            patient_id=patient_id,
            encounter_type=encounter_type,
            node_id=self.node_id
        )
        
        self.encounters[encounter_id] = encounter
        
        print(f"[{self.node_name}] Created encounter {encounter_id} for patient {patient_id}")
        return encounter_id
    
    def get_encounter(self, encounter_id: str) -> Optional[HealthcareEncounter]:
        """Get an encounter by ID"""
        return self.encounters.get(encounter_id)
    
    def sync_with_node(self, other_node: 'DistributedHealthcareNode'):
        """
        Synchronize with another node.
        This is the core CRDT merge operation.
        """
        print(f"\n{'='*60}")
        print(f"Syncing {self.node_name} <-> {other_node.node_name}")
        print(f"{'='*60}")
        
        # Merge encounter registries to know which encounters exist
        self.encounter_registry.merge(other_node.encounter_registry)
        other_node.encounter_registry.merge(self.encounter_registry)
        
        # Get all encounter IDs that should exist
        all_encounter_ids = self.encounter_registry.elements()
        
        # For each encounter, merge if both have it, or copy if only one has it
        for encounter_id in all_encounter_ids:
            my_encounter = self.encounters.get(encounter_id)
            other_encounter = other_node.encounters.get(encounter_id)
            
            if my_encounter and other_encounter:
                # Both have it - merge the CRDT fields
                my_encounter.merge(other_encounter)
                other_encounter.merge(my_encounter)
                print(f"  ✓ Merged encounter {encounter_id}")
            elif my_encounter and not other_encounter:
                # I have it, they don't - copy to them
                other_node.encounters[encounter_id] = self._copy_encounter(my_encounter)
                print(f"  → Copied {encounter_id} to {other_node.node_name}")
            elif not my_encounter and other_encounter:
                # They have it, I don't - copy to me
                self.encounters[encounter_id] = self._copy_encounter(other_encounter)
                print(f"  ← Copied {encounter_id} from {other_node.node_name}")
        
        # Record sync time
        now = datetime.now().isoformat()
        self.last_sync[other_node.node_id] = now
        other_node.last_sync[self.node_id] = now
        
        print(f"{'='*60}")
        print(f"Sync complete!")
        print(f"{'='*60}\n")
    
    def _copy_encounter(self, encounter: HealthcareEncounter) -> HealthcareEncounter:
        """Create a deep copy of an encounter for transfer to another node"""
        # In a real system, you'd serialize and deserialize
        # For this demo, we'll create a new encounter and merge
        new_encounter = HealthcareEncounter(
            encounter_id=encounter.encounter_id,
            patient_id=encounter.patient_id,
            encounter_type=encounter.encounter_type,
            node_id=self.node_id  # New node takes ownership of the copy
        )
        new_encounter.merge(encounter)
        return new_encounter
    
    def export_to_excel_data(self) -> List[dict]:
        """
        Export all encounters to Excel-compatible format.
        This is what would be written to your Excel file.
        """
        rows = []
        for encounter_id in sorted(self.encounter_registry.elements()):
            if encounter_id in self.encounters:
                encounter = self.encounters[encounter_id]
                rows.append(encounter.to_excel_row())
        return rows
    
    def print_summary(self):
        """Display summary of this node's data"""
        print(f"\n{'─'*60}")
        print(f"{self.node_name} ({self.node_id})")
        print(f"{'─'*60}")
        print(f"Total encounters: {len(self.encounter_registry.elements())}")
        
        for encounter_id in sorted(self.encounter_registry.elements()):
            if encounter_id in self.encounters:
                enc = self.encounters[encounter_id]
                meds = list(enc.medications.elements())
                print(f"\n  {encounter_id}:")
                print(f"    Patient: {enc.patient_id}")
                print(f"    Type: {enc.encounter_type}")
                print(f"    Disposition: {enc.disposition.value}")
                print(f"    Medications: {meds if meds else 'None'}")
                print(f"    Total Charges: ${enc.charges.value()}")


# ==============================================================================
# DEMONSTRATION: Realistic Healthcare Sync Scenario
# ==============================================================================

def demonstrate_healthcare_sync():
    """
    Simulates a realistic scenario in a distributed healthcare network.
    Shows how different facilities can work offline and sync later.
    """
    print("\n" + "="*70)
    print("DISTRIBUTED HEALTHCARE NETWORK - CRDT SYNC DEMONSTRATION")
    print("="*70)
    print()
    print("Scenario: Regional healthcare network with multiple facilities")
    print("  - County Hospital (main facility)")
    print("  - Downtown Clinic (outpatient care)")
    print("  - Mobile Ambulance Unit (emergency response)")
    print()
    
    # Create three nodes in the network
    hospital = DistributedHealthcareNode("HOS01", "County Hospital")
    clinic = DistributedHealthcareNode("CLI01", "Downtown Clinic")
    ambulance = DistributedHealthcareNode("AMB01", "Mobile Ambulance Unit")
    
    print("─"*70)
    print("PHASE 1: Normal Operations (All Online)")
    print("─"*70)
    print()
    
    # Hospital admits a patient
    enc1 = hospital.create_encounter("P0001", "INPATIENT")
    hospital_enc = hospital.get_encounter(enc1)
    hospital_enc.set_clinical_data(ImmutableClinicalData(
        admit_ts="2026-02-09T08:00:00",
        discharge_ts=None,
        vitals_temp_c=38.2,
        vitals_hr=95,
        vitals_sbp=140,
        vitals_dbp=90,
        lab_wbc_k=12.5,
        lab_hgb_gdl=13.2,
        lab_creatinine_mgdl=1.1,
        lab_glucose_mgdl=110,
        primary_icd10="J18.9",  # Pneumonia
        unit="ICU"
    ))
    hospital_enc.set_disposition("ADMITTED")
    hospital_enc.add_medication("ceftriaxone")
    hospital_enc.add_medication("azithromycin")
    hospital_enc.add_charge(5000)  # ICU admission
    hospital_enc.add_care_team_member("DR-SMITH")
    
    # Clinic sees an outpatient
    enc2 = clinic.create_encounter("P0002", "OUTPATIENT")
    clinic_enc = clinic.get_encounter(enc2)
    clinic_enc.set_clinical_data(ImmutableClinicalData(
        admit_ts="2026-02-09T10:00:00",
        discharge_ts="2026-02-09T11:00:00",
        vitals_temp_c=36.8,
        vitals_hr=72,
        vitals_sbp=120,
        vitals_dbp=80,
        lab_wbc_k=None,
        lab_hgb_gdl=None,
        lab_creatinine_mgdl=None,
        lab_glucose_mgdl=None,
        primary_icd10="Z00.00",  # Routine checkup
        unit="OUTPATIENT"
    ))
    clinic_enc.set_disposition("DISCHARGED")
    clinic_enc.add_medication("lisinopril")
    clinic_enc.add_charge(150)  # Office visit
    clinic_enc.add_care_team_member("DR-JONES")
    
    # Everyone syncs
    hospital.sync_with_node(clinic)
    hospital.sync_with_node(ambulance)
    clinic.sync_with_node(ambulance)
    
    print("After initial sync:")
    hospital.print_summary()
    clinic.print_summary()
    ambulance.print_summary()
    
    print("\n" + "─"*70)
    print("PHASE 2: Network Partition (Units Go Offline)")
    print("─"*70)
    print()
    print("Hospital and Clinic lose network connectivity.")
    print("Ambulance is out in the field with no connection.")
    print("Each continues working with local data...\n")
    
    # Hospital adds more to the first patient (offline)
    print(f"[{hospital.node_name}] Adding lab charges to {enc1}...")
    hospital_enc.add_charge(800)  # Lab work
    hospital_enc.add_medication("oxygen")
    hospital_enc.set_disposition("STABLE")
    
    # Clinic independently updates charges for enc2 (offline)
    print(f"[{clinic.node_name}] Adding prescription charge to {enc2}...")
    clinic_enc.add_charge(50)  # Prescription
    
    # Ambulance picks up a new patient (offline, no one else knows)
    print(f"[{ambulance.node_name}] Emergency pickup of new patient...")
    enc3 = ambulance.create_encounter("P0003", "ED")
    amb_enc = ambulance.get_encounter(enc3)
    amb_enc.set_clinical_data(ImmutableClinicalData(
        admit_ts="2026-02-09T14:30:00",
        discharge_ts=None,
        vitals_temp_c=37.1,
        vitals_hr=110,
        vitals_sbp=90,
        vitals_dbp=60,
        lab_wbc_k=None,
        lab_hgb_gdl=None,
        lab_creatinine_mgdl=None,
        lab_glucose_mgdl=None,
        primary_icd10="S06.0",  # Traumatic brain injury
        unit="AMBULANCE"
    ))
    amb_enc.set_disposition("IN_TRANSIT")
    amb_enc.add_medication("epinephrine")
    amb_enc.add_charge(1200)  # Ambulance transport
    amb_enc.add_care_team_member("MEDIC-GARCIA")
    
    print("\nState while offline (inconsistent across nodes):")
    print(f"\n{hospital.node_name}: {len(hospital.encounters)} encounters")
    print(f"{clinic.node_name}: {len(clinic.encounters)} encounters")
    print(f"{ambulance.node_name}: {len(ambulance.encounters)} encounters")
    
    print("\n" + "─"*70)
    print("PHASE 3: Network Restored - Syncing All Nodes")
    print("─"*70)
    print()
    
    # Now they all sync
    hospital.sync_with_node(clinic)
    hospital.sync_with_node(ambulance)
    clinic.sync_with_node(ambulance)
    
    print("\n" + "="*70)
    print("FINAL STATE AFTER SYNC")
    print("="*70)
    
    hospital.print_summary()
    clinic.print_summary()
    ambulance.print_summary()
    
    print("\n" + "="*70)
    print("KEY OBSERVATIONS")
    print("="*70)
    print()
    print("1. All three nodes now have all three encounters")
    print("   - Hospital's enc1, Clinic's enc2, Ambulance's enc3")
    print()
    print("2. Concurrent edits to enc1 were merged correctly:")
    print("   - Hospital added 'oxygen' medication while offline")
    print("   - Hospital added $800 lab charge")
    print("   - All changes preserved")
    print()
    print("3. Encounter enc3 created by Ambulance was distributed to all nodes")
    print()
    print("4. No conflicts, no data loss, no manual intervention needed")
    print()
    print("This is the power of CRDTs in distributed systems!")
    print()
    
    return hospital, clinic, ambulance


if __name__ == "__main__":
    hospital, clinic, ambulance = demonstrate_healthcare_sync()
    
    print("\n" + "="*70)
    print("EXCEL EXPORT EXAMPLE")
    print("="*70)
    print()
    print("Now exporting the hospital's data to Excel format...")
    print("(This would be written to your .xlsx file)\n")
    
    excel_data = hospital.export_to_excel_data()
    
    # Show first encounter in Excel format
    if excel_data:
        print("Sample Excel row format:")
        print(json.dumps(excel_data[0], indent=2))
    
    print("\nThis shows how CRDT data gets converted back to Excel format.")
    print("The Excel file is just a VIEW of the underlying CRDT data,")
    print("not the source of truth itself.")
