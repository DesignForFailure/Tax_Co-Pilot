/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Dynamic income-form rows shared by the Calculate and What-If pages.
   Buttons declare data-add-row="<section>"; rows are removed via the
   .remove-btn inside each .dynamic-row. Spouse toggling and state-option
   refresh only activate when the page has the matching elements.
   When the server sends a posted form back (a refusal, or a what-if
   result), the form carries the posted fields as JSON in data-posted and
   this script refills it, because the page allows no inline script. */
(function () {
    var counters = {
        p_w2: 1, p_1099int: 0, p_1099div: 0, p_1099b: 0, p_1099nec: 0,
        s_w2: 0, s_1099int: 0, s_1099div: 0, s_1099b: 0, s_1099nec: 0,
        edu: 0
    };

    function getTemplate(section, idx) {
        var prefix = section + '_' + idx;
        if (section.endsWith('_w2')) {
            return '<div class="dynamic-row" data-section="' + section + '" data-index="' + idx + '">'
                + '<button type="button" class="remove-btn">Remove</button>'
                + '<div><label>Employer</label><input type="text" name="' + prefix + '_employer" placeholder="Employer name"></div>'
                + '<div class="form-row">'
                + '<div><label>Wages (Box 1)</label><input type="text" name="' + prefix + '_wages" placeholder="85000"></div>'
                + '<div><label>Federal Withheld (Box 2)</label><input type="text" name="' + prefix + '_federal_withheld" placeholder="12000"></div>'
                + '</div>'
                + '<div class="form-row-3">'
                + '<div><label>Social Security Wages (Box 3)</label><input type="text" name="' + prefix + '_ss_wages" placeholder="Blank = Box 1"></div>'
                + '<div><label>Social Security Tax Withheld (Box 4)</label><input type="text" name="' + prefix + '_ss_withheld" placeholder="5270"></div>'
                + '<div><label>Social Security Tips (Box 7)</label><input type="text" name="' + prefix + '_ss_tips" placeholder="0"></div>'
                + '</div>'
                + '<div class="form-row">'
                + '<div><label>Medicare Wages (Box 5)</label><input type="text" name="' + prefix + '_medicare_wages" placeholder="Blank = Box 1"></div>'
                + '<div><label>Medicare Tax Withheld (Box 6)</label><input type="text" name="' + prefix + '_medicare_withheld" placeholder="1233"></div>'
                + '</div>'
                + '<div class="form-row-3">'
                + '<div><label>State (Box 15)</label><input type="text" name="' + prefix + '_state" placeholder="GA" maxlength="2"></div>'
                + '<div><label>State Wages (Box 16)</label><input type="text" name="' + prefix + '_state_wages" placeholder="85000"></div>'
                + '<div><label>State Withheld (Box 17)</label><input type="text" name="' + prefix + '_state_withheld" placeholder="4000"></div>'
                + '</div></div>';
        }
        if (section.endsWith('_1099int')) {
            return '<div class="dynamic-row" data-section="' + section + '" data-index="' + idx + '">'
                + '<button type="button" class="remove-btn">Remove</button>'
                + '<div><label>Payer Name</label><input type="text" name="' + prefix + '_payer" placeholder="Bank name"></div>'
                + '<div class="form-row">'
                + '<div><label>Interest Income (Box 1)</label><input type="text" name="' + prefix + '_interest" placeholder="500"></div>'
                + '<div><label>Federal Withheld</label><input type="text" name="' + prefix + '_federal_withheld" placeholder="0"></div>'
                + '</div></div>';
        }
        if (section.endsWith('_1099div')) {
            return '<div class="dynamic-row" data-section="' + section + '" data-index="' + idx + '">'
                + '<button type="button" class="remove-btn">Remove</button>'
                + '<div><label>Payer Name</label><input type="text" name="' + prefix + '_payer" placeholder="Brokerage name"></div>'
                + '<div class="form-row-3">'
                + '<div><label>Ordinary Dividends (Box 1a)</label><input type="text" name="' + prefix + '_ordinary" placeholder="1000"></div>'
                + '<div><label>Qualified Dividends (Box 1b)</label><input type="text" name="' + prefix + '_qualified" placeholder="800"></div>'
                + '<div><label>Federal Withheld</label><input type="text" name="' + prefix + '_federal_withheld" placeholder="0"></div>'
                + '</div></div>';
        }
        if (section.endsWith('_1099nec')) {
            return '<div class="dynamic-row" data-section="' + section + '" data-index="' + idx + '">'
                + '<button type="button" class="remove-btn">Remove</button>'
                + '<div><label>Payer Name</label><input type="text" name="' + prefix + '_payer" placeholder="Client name"></div>'
                + '<div class="form-row">'
                + '<div><label>Nonemployee Compensation (Box 1)</label><input type="text" name="' + prefix + '_compensation" placeholder="30000"></div>'
                + '<div><label>Federal Withheld (Box 4)</label><input type="text" name="' + prefix + '_federal_withheld" placeholder="0"></div>'
                + '</div></div>';
        }
        if (section === 'edu') {
            return '<div class="dynamic-row" data-section="' + section + '" data-index="' + idx + '">'
                + '<button type="button" class="remove-btn">Remove</button>'
                + '<div class="form-row">'
                + '<div><label>Student Name</label><input type="text" name="' + prefix + '_student" placeholder="Student name"></div>'
                + '<div><label>Qualified Expenses</label><input type="text" name="' + prefix + '_expenses" placeholder="4000"></div>'
                + '</div></div>';
        }
        if (section.endsWith('_1099b')) {
            return '<div class="dynamic-row" data-section="' + section + '" data-index="' + idx + '">'
                + '<button type="button" class="remove-btn">Remove</button>'
                + '<div><label>Description</label><input type="text" name="' + prefix + '_desc" placeholder="AAPL sale"></div>'
                + '<div class="form-row">'
                + '<div><label>Proceeds</label><input type="text" name="' + prefix + '_proceeds" placeholder="900"></div>'
                + '<div><label>Cost Basis</label><input type="text" name="' + prefix + '_basis" placeholder="200"></div>'
                + '</div>'
                + '<div class="form-row">'
                + '<div><label>Federal Withheld</label><input type="text" name="' + prefix + '_federal_withheld" placeholder="0"></div>'
                + '<div class="checkbox-row"><input type="checkbox" name="' + prefix + '_long_term" value="1"><label class="u-mb-0">Long-term (held &gt; 1 year)</label></div>'
                + '</div></div>';
        }
        return '';
    }

    function addRowAt(section, idx) {
        var container = document.getElementById(section + '_container');
        if (!container) return;
        var div = document.createElement('div');
        div.innerHTML = getTemplate(section, idx);
        container.appendChild(div.firstChild);
    }

    function addRow(section) {
        var idx = counters[section];
        counters[section] = idx + 1;
        addRowAt(section, idx);
    }

    document.addEventListener('click', function (e) {
        var addBtn = e.target.closest('[data-add-row]');
        if (addBtn) {
            addRow(addBtn.getAttribute('data-add-row'));
            return;
        }
        var removeBtn = e.target.closest('.remove-btn');
        if (removeBtn) {
            var row = removeBtn.closest('.dynamic-row');
            if (row) {
                row.parentElement.removeChild(row);
            }
        }
    });

    var filingSelect = document.getElementById('filing_status');
    var spouseSection = document.getElementById('spouse_section');

    function spouseHasEntries() {
        return Array.prototype.slice.call(
            spouseSection.querySelectorAll('input, select')
        ).some(function (control) {
            return control.type === 'checkbox' ? control.checked : control.value.trim() !== '';
        });
    }

    // keepFilled is true only for a form the server sent back: a refusal
    // that says to clear the spouse section must not leave it hidden.
    function toggleSpouse(keepFilled) {
        if (!filingSelect || !spouseSection) return;
        if (filingSelect.value === 'mfj' || (keepFilled === true && spouseHasEntries())) {
            spouseSection.classList.add('visible');
        } else {
            spouseSection.classList.remove('visible');
        }
    }

    if (filingSelect && spouseSection) {
        filingSelect.addEventListener('change', toggleSpouse);
    }

    var yearSelect = document.getElementById('tax_year');
    var stateSelect = document.getElementById('state_of_residence');
    var availableStatesByYear = {};
    if (yearSelect && yearSelect.getAttribute('data-states-by-year')) {
        try {
            availableStatesByYear = JSON.parse(yearSelect.getAttribute('data-states-by-year'));
        } catch (err) {
            availableStatesByYear = {};
        }
    }

    function refreshStateOptions() {
        if (!yearSelect || !stateSelect) return;
        var previous = stateSelect.value;
        var states = availableStatesByYear[yearSelect.value] || [];

        stateSelect.innerHTML = '<option value="">— None —</option>';
        states.forEach(function (stateCode) {
            var opt = document.createElement('option');
            opt.value = stateCode;
            opt.textContent = stateCode;
            stateSelect.appendChild(opt);
        });

        if (states.indexOf(previous) !== -1) {
            stateSelect.value = previous;
        }
    }

    if (yearSelect && stateSelect) {
        yearSelect.addEventListener('change', refreshStateOptions);
    }

    // Section and index of a row field, e.g. "p_w2_3_wages" or "edu_0_expenses".
    var ROW_FIELD = /^((?:p|s)_(?:w2|1099int|1099div|1099b|1099nec)|edu)_(\d+)_/;

    function readPosted() {
        var form = document.querySelector('form[data-posted]');
        if (!form) return null;
        try {
            var posted = JSON.parse(form.getAttribute('data-posted'));
            return posted && typeof posted === 'object' ? { form: form, values: posted } : null;
        } catch (err) {
            return null;
        }
    }

    function isPosted(values, name) {
        return Object.prototype.hasOwnProperty.call(values, name);
    }

    // Rows exist only in the page, so the posted field names are the only
    // record of them. Each row comes back under the index it was posted
    // with: removing a row leaves a gap, and renumbering would move a
    // value into another row.
    function restoreRows(values) {
        var wanted = {};
        Object.keys(values).forEach(function (name) {
            var match = ROW_FIELD.exec(name);
            if (!match) return;
            wanted[match[1]] = wanted[match[1]] || {};
            wanted[match[1]][match[2]] = true;
        });
        Object.keys(counters).forEach(function (section) {
            var container = document.getElementById(section + '_container');
            if (!container) return;
            var indices = wanted[section] || {};
            var present = {};
            Array.prototype.slice.call(container.querySelectorAll('.dynamic-row')).forEach(function (row) {
                var idx = row.getAttribute('data-index');
                if (indices[idx]) {
                    present[idx] = true;
                } else {
                    // The first W-2 row is part of the page; the user removed it.
                    container.removeChild(row);
                }
            });
            Object.keys(indices).sort(function (a, b) { return a - b; }).forEach(function (idx) {
                if (!present[idx]) addRowAt(section, idx);
                // The next added row must not reuse a posted index.
                counters[section] = Math.max(counters[section], Number(idx) + 1);
            });
        });
    }

    function restoreControl(control, values) {
        if (!control.name || control.name === 'csrf_token') return;
        if (control.type === 'checkbox' || control.type === 'radio') {
            // An unticked box is not posted at all.
            control.checked = isPosted(values, control.name) && values[control.name] === control.value;
            return;
        }
        if (!isPosted(values, control.name)) return;
        if (control.tagName === 'SELECT') {
            var match = Array.prototype.slice.call(control.options).some(function (option) {
                return option.value === values[control.name];
            });
            // A value the list does not offer (an unsupported year, a state
            // with no pack that year) keeps the choice the server rendered.
            if (match) control.value = values[control.name];
            return;
        }
        if (control.tagName === 'INPUT' || control.tagName === 'TEXTAREA') {
            control.value = values[control.name];
        }
    }

    function restoreValues(form, values) {
        Array.prototype.slice.call(form.elements).forEach(function (control) {
            restoreControl(control, values);
        });
    }

    function init() {
        var posted = readPosted();
        if (posted) {
            restoreRows(posted.values);
            // The state list depends on the year, so the year goes first.
            if (yearSelect) restoreControl(yearSelect, posted.values);
        }
        refreshStateOptions();
        if (posted) restoreValues(posted.form, posted.values);
        toggleSpouse(posted !== null);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
