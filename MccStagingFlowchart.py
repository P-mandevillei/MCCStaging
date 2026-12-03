from Patient import Patient

class Stage:
  def __init__(self, path, stage):
    self.set(path, stage)
    return None
  def set(self, path: bool, stage: str):
    if not isinstance(path, bool):
      raise ValueError(f"path should be a boolean (true for pathological stage, false for clinical stage), but you supplied {path}")
    if stage not in ["I", "IIA", "IIB", "III", "IIIA", "IIIB", "IV"]:
      raise ValueError(f"stage should be one of I, IIA, IIB, III, IV, but you supplied {stage}")
    if ((not path) and (stage in ["IIIA", "IIIB"])):
      raise ValueError(f"There is no Clinical Stage {stage}; did you mean Clinical Stage III?")
    if (path and (stage == "III")):
      raise ValueError(f"There is no Pathological Stage III; did you mean Clinical Stage III?")
    self.__path = path
    self.__stage = stage
    return self
  def __str__(self) -> str:
    return f"{'Pathological' if self.__path else 'Clinical'} Stage {self.__stage}"
  def stage(self):
    return self.__stage
  def is_path(self):
    return self.__path
  def numeric_stage(self):
    if self.__stage == "I":
      return 1
    if self.__stage == "IIA" or self.__stage == "IIB":
      return 2
    if self.__stage == "III" or self.__stage == "IIIA" or self.__stage == "IIIB":
      return 3
    if self.__stage == "IV":
      return 4

class MccStagingFlowchart:
  def __init__(self, patient: Patient):
    self.patient = patient
    return None

  def stage(self):
    validation, msg = self.patient.validate()
    if not validation:
      return validation, None, None, msg
    pt = self.patient
    n1 = pt.decide_dist_met()
    n2 = pt.decide_dist_met_path()
    n3 = pt.decide_in_transit_met()
    n4 = pt.decide_in_transit_met_path()
    n5 = pt.decide_ln_path()
    n6 = pt.decide_ln_eval_performed_success_or_unknown_primary()
    n7 = pt.decide_ln_path_or_unknown_primary()
    n8 = pt.decide_clinically_pos_ln()
    n9 = pt.decide_unknown_primary()
    n10 = pt.decide_local_invasion()
    n11 = pt.decide_primary_strictly_larger_than_2cm()
    n12 = pt.decide_clinically_pos_ln()
    n13 = pt.decide_local_invasion()
    n14 = pt.decide_primary_strictly_larger_than_2cm()
    nodes = [n1, n2, n3, n4, n5, n6, n7, n8, n9, n10, n11, n12, n13, n14]
    stage = None
    if n1:
      if n2:
        stage = Stage(True, "IV")
      else:
        stage = Stage(False, "IV")
    else:
      if n3:
        if n4:
          stage = Stage(True, "IIIB")
        else:
          if n5:
            stage = Stage(True, "IIIB")
          else:
            stage = Stage(False, "III")
      else:
        if n6:
          if n7:
            if n8:
              if n9:
                stage = Stage(True, "IIIA")
              else:
                stage = Stage(True, "IIIB")
            else:
              stage = Stage(True, "IIIA")
          else:
            if n10:
              stage = Stage(True, "IIB")
            else:
              if n11:
                stage = Stage(True, "IIA")
              else:
                stage = Stage(True, "I")
        else:
          if n12:
            stage = Stage(False, "III")
          else:
            if n13:
              stage = Stage(False, "IIB")
            else:
              if n14:
                stage = Stage(False, "IIA")
              else:
                stage = Stage(False, "I")
    return validation, stage, nodes, msg
