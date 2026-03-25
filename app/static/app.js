async function loadLocations() {
  const response = await fetch("/api/locations");
  if (!response.ok) {
    throw new Error("Unable to load location data");
  }
  return response.json();
}

function fillSelect(select, items, placeholder, selectedValue) {
  select.innerHTML = "";
  const placeholderOption = document.createElement("option");
  placeholderOption.value = "";
  placeholderOption.textContent = placeholder;
  select.appendChild(placeholderOption);

  items.forEach((item) => {
    const option = document.createElement("option");
    option.value = item;
    option.textContent = item;
    option.selected = item === selectedValue;
    select.appendChild(option);
  });
}

function wireAgeCalculator(scope) {
  const dobInput = scope.querySelector("[data-dob-input]");
  const ageOutput = scope.querySelector("[data-age-output]");
  if (!dobInput || !ageOutput) {
    return;
  }

  const calculateAge = () => {
    if (!dobInput.value) {
      ageOutput.value = "";
      return;
    }
    const dob = new Date(dobInput.value);
    const today = new Date();
    let age = today.getFullYear() - dob.getFullYear();
    const hasHadBirthday =
      today.getMonth() > dob.getMonth() ||
      (today.getMonth() === dob.getMonth() && today.getDate() >= dob.getDate());
    if (!hasHadBirthday) {
      age -= 1;
    }
    ageOutput.value = Number.isNaN(age) ? "" : age;
  };

  dobInput.addEventListener("change", calculateAge);
  calculateAge();
}

function wireLocationForms(locations) {
  const locationMap = new Map(
    locations.map((district) => [
      district.name,
      new Map(
        district.taluks.map((taluk) => [taluk.name, taluk.villages]),
      ),
    ]),
  );

  document.querySelectorAll("[data-location-form]").forEach((form) => {
    const districtSelect = form.querySelector("[data-district-select]");
    const talukSelect = form.querySelector("[data-taluk-select]");
    const villageSelect = form.querySelector("[data-village-select]");

    if (!districtSelect || !talukSelect || !villageSelect) {
      return;
    }

    const selectedDistrict = districtSelect.dataset.selected || "";
    const selectedTaluk = talukSelect.dataset.selected || "";
    const selectedVillage = villageSelect.dataset.selected || "";

    const districtNames = locations.map((item) => item.name);
    fillSelect(districtSelect, districtNames, "Choose district", selectedDistrict);

    const refreshTaluks = (preserveTaluk = false, preserveVillage = false) => {
      const district = districtSelect.value;
      const talukNames = district ? Array.from(locationMap.get(district).keys()) : [];
      fillSelect(
        talukSelect,
        talukNames,
        district ? "Choose taluk" : "Select district first",
        preserveTaluk ? selectedTaluk : "",
      );
      refreshVillages(preserveVillage);
    };

    const refreshVillages = (preserveVillage = false) => {
      const district = districtSelect.value;
      const taluk = talukSelect.value;
      const villageNames =
        district && taluk && locationMap.get(district)?.get(taluk)
          ? locationMap.get(district).get(taluk)
          : [];
      fillSelect(
        villageSelect,
        villageNames,
        taluk ? "Choose village" : "Select taluk first",
        preserveVillage ? selectedVillage : "",
      );
    };

    districtSelect.addEventListener("change", () => refreshTaluks(false, false));
    talukSelect.addEventListener("change", () => refreshVillages(false));

    refreshTaluks(true, true);
    wireAgeCalculator(form);
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  try {
    const locations = await loadLocations();
    wireLocationForms(locations);
  } catch (error) {
    console.error(error);
  }
});
