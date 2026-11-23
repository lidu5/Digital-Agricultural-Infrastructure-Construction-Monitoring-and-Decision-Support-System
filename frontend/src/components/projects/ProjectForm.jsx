import { useState, useEffect, useRef } from 'react'
import { X, ChevronDown, Check } from 'lucide-react'
import { useAuth } from '../../contexts/AuthContext'
import api from '../../api'
import Card, { CardContent, CardHeader, CardTitle } from '../ui/Card'
import Button from '../ui/Button'
import Input, { Select } from '../ui/Input'
import LocationInput, { EMPTY_LOCATION } from './LocationInput'
import { isInEthiopia } from '../../utils/ethiopiaBoundary'
import toast from 'react-hot-toast'
// Returns an error message, or null if the coordinates are valid
const validateCoordinates = ({ latitude, longitude }) => {
  const hasLat = latitude !== '' && latitude != null
  const hasLon = longitude !== '' && longitude != null
  if (!hasLat && !hasLon) return null // both empty is allowed
  if (hasLat !== hasLon) return 'Enter both latitude and longitude, or leave both empty.'

  const lat = Number(latitude)
  const lon = Number(longitude)
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
    return 'Latitude and longitude must be valid numbers.'
  }
  if (!isInEthiopia(lat, lon)) {
    return 'These coordinates are outside Ethiopia. Please check the latitude and longitude.'
  }
  return null
}

export default function ProjectForm({ onClose, onSuccess, editingProject = null }) {
  const { user, isAdmin, isRegionalManager, userRegion } = useAuth()
  const [loading, setLoading] = useState(false)
  const [showCoordError, setShowCoordError] = useState(false)
  const [fieldErrors, setFieldErrors] = useState({})
  const [showCropMenu, setShowCropMenu] = useState(false)
  const cropMenuRef = useRef(null)

  // Close the crop menu on outside click or Escape.
  useEffect(() => {
    if (!showCropMenu) return
    const onMouseDown = (e) => {
      if (cropMenuRef.current && !cropMenuRef.current.contains(e.target)) {
        setShowCropMenu(false)
      }
    }
    const onKeyDown = (e) => {
      if (e.key === 'Escape') setShowCropMenu(false)
    }
    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [showCropMenu])
  const [lookupData, setLookupData] = useState({
    regions: [],
    zones: [],
    woredas: [],
    kebeles: [],
    projectTypes: [],
    waterSources: [],
    irrigationTechnologies: [],
    irrigationSystems: [],
    projectCategories: [],
    financingSources: [],
    crops: [],
    programs: [],
  })

  const [formData, setFormData] = useState({
    project_name: '',
    project_code: '',
    region: userRegion || '',
    zone: '',
    woreda: '',
    kebele: '',
    project_type: '',
    water_source: '',
    irrigation_technology: '',
    irrigation_system: '',
    category: '',
    financing_source: '',
    program: '',
    designed_irrigable_area_ha: '',
    target_beneficiaries_thh: '',
    target_beneficiaries_male: '',
    target_beneficiaries_female: '',
    location: EMPTY_LOCATION,
    crops: [],
  })

  useEffect(() => {
    loadLookupData()
    if (editingProject) {
      setFormData({
        project_name: editingProject.project_name || '',
        project_code: editingProject.project_code || '',
        region: editingProject.region || '',
        zone: editingProject.zone || '',
        woreda: editingProject.woreda || '',
        kebele: editingProject.kebele || '',
        project_type: editingProject.project_type || '',
        water_source: editingProject.water_source || '',
        irrigation_technology: editingProject.irrigation_technology || '',
        irrigation_system: editingProject.irrigation_system || '',
        category: editingProject.category || '',
        financing_source: editingProject.financing_source || '',
        program: editingProject.program || '',
        designed_irrigable_area_ha: editingProject.designed_irrigable_area_ha || '',
        target_beneficiaries_thh: editingProject.target_beneficiaries_thh || '',
        target_beneficiaries_male: editingProject.target_beneficiaries_male || '',
        target_beneficiaries_female: editingProject.target_beneficiaries_female || '',
        location: {
          input_mode: editingProject.input_mode || (editingProject.latitude != null ? 'decimal' : 'utm'),
          utm_zone: editingProject.utm_zone ?? 37,
          utm_hemisphere: editingProject.utm_hemisphere || 'N',
          utm_easting: editingProject.utm_easting ?? '',
          utm_northing: editingProject.utm_northing ?? '',
          datum: editingProject.datum || 'wgs84',
          elevation: editingProject.elevation ?? '',
          position_method: editingProject.position_method || '',
          latitude: editingProject.latitude ?? '',
          longitude: editingProject.longitude ?? '',
        },
        crops: editingProject.crops || [],
      })
    }
  }, [editingProject])

  const loadLookupData = async () => {
    try {
      const [
        regionsRes,
        zonesRes,
        woredasRes,
        kebelesRes,
        projectTypesRes,
        waterSourcesRes,
        irrigationTechRes,
        irrigationSysRes,
        projectCatRes,
        financingRes,
        cropsRes,
        programsRes,
      ] = await Promise.all([
        api.get('/geography/regions/'),
        api.get('/geography/zones/'),
        api.get('/geography/woredas/'),
        api.get('/geography/kebeles/'),
        api.get('/geography/project-types/'),
        api.get('/geography/water-sources/'),
        api.get('/geography/irrigation-technologies/'),
        api.get('/geography/irrigation-systems/'),
        api.get('/geography/project-categories/'),
        api.get('/geography/financing-sources/'),
        api.get('/geography/crops/'),
        api.get('/projects/programs/'),
      ])

      setLookupData({
        regions: regionsRes.data,
        zones: zonesRes.data,
        woredas: woredasRes.data,
        kebeles: kebelesRes.data,
        projectTypes: projectTypesRes.data,
        waterSources: waterSourcesRes.data,
        irrigationTechnologies: irrigationTechRes.data,
        irrigationSystems: irrigationSysRes.data,
        projectCategories: projectCatRes.data,
        financingSources: financingRes.data,
        crops: cropsRes.data,
        programs: programsRes.data,
      })
    } catch (err) {
      console.error('Failed to load lookup data:', err)
    }
  }

  const coordError = validateCoordinates(formData)

  const handleSubmit = async (e) => {
    e.preventDefault()

    const { target_beneficiaries_thh, target_beneficiaries_male, target_beneficiaries_female } = formData
    if (
      target_beneficiaries_thh !== '' &&
      target_beneficiaries_male !== '' &&
      target_beneficiaries_female !== '' &&
      Number(target_beneficiaries_thh) !==
        Number(target_beneficiaries_male) + Number(target_beneficiaries_female)
    ) {
      const total = Number(target_beneficiaries_male) + Number(target_beneficiaries_female)
      setFieldErrors({
        target_beneficiaries_thh: [
          'Target Beneficiaries (Households) must equal ' +
          `Male Beneficiaries + Female Beneficiaries (${total}).`
        ],
      })
      setTimeout(() => {
        document.querySelector('.border-red-500')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      }, 0)
      return
    }

    if (coordError) {
      setShowCoordError(true)
      setTimeout(() => {
        document.getElementById('coord-error')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      }, 0)
      return
    }

    setLoading(true)
    setFieldErrors({})

    try {
      const { location, ...rest } = formData
      const payload = { ...rest, ...location }

      // UTM mode with nothing entered = "no location", not an error.
      const utmEmpty =
        payload.input_mode === 'utm' &&
        !payload.utm_easting && !payload.utm_northing
      if (utmEmpty) payload.input_mode = ''

      // Regional managers can only create in their region
      if (isRegionalManager) {
        payload.region = userRegion
      }

      // Convert empty strings to null for optional fields — but keep ''
      // for the CharFields below: the API accepts blank strings there
      // and rejects null, which would fail the whole request.
      const BLANK_OK = new Set(['input_mode', 'utm_hemisphere', 'datum', 'position_method'])
      Object.keys(payload).forEach(key => {
        if (payload[key] === '' && !BLANK_OK.has(key)) {
          payload[key] = null
        }
      })

      if (editingProject) {
        await api.put(`/projects/projects/${editingProject.project_id}/`, payload)
      } else {
        await api.post('/projects/projects/', payload)
      }

      onSuccess()
      onClose()
    } catch (err) {
      console.error('Failed to save project:', err)
      const data = err.response?.data
      if (err.response?.status === 400 && data && typeof data === 'object' && !Array.isArray(data)) {
        setFieldErrors(data)
        toast.error('Please fix the highlighted fields.')
        setTimeout(() => {
          document.querySelector('.border-red-500')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
        }, 0)
      } else {
        toast.error('Failed to save project: ' + (data?.detail || err.message || 'Unknown error'))
      }
    } finally {
      setLoading(false)
    }
  }

  const toggleCrop = (cropId) => {
    setFormData((prev) => ({
      ...prev,
      crops: prev.crops.includes(cropId)
        ? prev.crops.filter((id) => id !== cropId)
        : [...prev.crops, cropId],
    }))
  }

  // First error message for a field, from the API's 400 response ({field: [msgs]})
  const fieldError = (name) => {
    const v = fieldErrors[name]
    return Array.isArray(v) ? v[0] : (v || null)
  }

  const LOCATION_FIELDS = new Set([
    'input_mode', 'utm_zone', 'utm_hemisphere', 'utm_easting', 'utm_northing',
    'datum', 'elevation', 'position_method', 'latitude', 'longitude',
    'gps_location', 'location', 'non_field_errors',
  ])
  const locationErrors = Object.entries(fieldErrors)
    .filter(([k]) => LOCATION_FIELDS.has(k))
    .flatMap(([, v]) => (Array.isArray(v) ? v : [v]))

  const filteredZones = lookupData.zones.filter(z => z.region === parseInt(formData.region))
  const filteredWoredas = lookupData.woredas.filter(w => w.zone === parseInt(formData.zone))
  const filteredKebeles = lookupData.kebeles.filter(k => k.woreda === parseInt(formData.woreda))

  return (
    <div className="fixed inset-0 bg-slate-900/40 backdrop-blur-sm z-50 overflow-y-auto">
      <div className="min-h-screen flex items-start justify-center p-4 py-12">
        <Card className="w-full max-w-4xl">
        <CardHeader>
          <div className="flex justify-between items-center">
            <CardTitle>{editingProject ? 'Edit Project' : 'Create New Project'}</CardTitle>
            <button onClick={onClose}>
              <X className="w-5 h-5" />
            </button>
          </div>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-6">
            {/* Basic Information */}
            <div>
              <h3 className="text-lg font-semibold text-slate-900 mb-4">Basic Information</h3>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <Input
                  label="Project Name"
                  value={formData.project_name}
                  onChange={(e) => setFormData({ ...formData, project_name: e.target.value })}
                  error={fieldError('project_name')}
                  required
                />
                <Input
                  label="Project Code"
                  value={formData.project_code}
                  onChange={(e) => setFormData({ ...formData, project_code: e.target.value })}
                  error={fieldError('project_code')}
                  required
                />
              </div>
            </div>

            {/* Location */}
            <div>
              <h3 className="text-lg font-semibold text-slate-900 mb-4">Location</h3>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <Select
                  label="Region"
                  value={formData.region}
                  onChange={(e) => setFormData({ ...formData, region: e.target.value, zone: '', woreda: '', kebele: '' })}
                  required
                  disabled={isRegionalManager}
                  error={fieldError('region')}
                >
                  <option value="">Select Region</option>
                  {lookupData.regions.map((r) => (
                    <option key={r.id} value={r.id}>{r.name}</option>
                  ))}
                </Select>
                <Select
                  label="Zone"
                  value={formData.zone}
                  onChange={(e) => setFormData({ ...formData, zone: e.target.value, woreda: '', kebele: '' })}
                  required
                  disabled={!formData.region}
                  error={fieldError('zone')}
                >
                  <option value="">Select Zone</option>
                  {filteredZones.map((z) => (
                    <option key={z.id} value={z.id}>{z.name}</option>
                  ))}
                </Select>
                <Select
                  label="Woreda"
                  value={formData.woreda}
                  onChange={(e) => setFormData({ ...formData, woreda: e.target.value, kebele: '' })}
                  required
                  disabled={!formData.zone}
                  error={fieldError('woreda')}
                >
                  <option value="">Select Woreda</option>
                  {filteredWoredas.map((w) => (
                    <option key={w.id} value={w.id}>{w.name}</option>
                  ))}
                </Select>
                <Select
                  label="Kebele"
                  value={formData.kebele}
                  onChange={(e) => setFormData({ ...formData, kebele: e.target.value })}
                  disabled={!formData.woreda}
                  error={fieldError('kebele')}
                >
                  <option value="">Select Kebele (Optional)</option>
                  {filteredKebeles.map((k) => (
                    <option key={k.id} value={k.id}>{k.name}</option>
                  ))}
                </Select>
              </div>
              <div className="mt-4 pt-4 border-t border-slate-100">
                <h4 className="text-sm font-semibold text-slate-700 mb-3">Site Location (GPS / Survey)</h4>
                <LocationInput
                  value={formData.location}
                  onChange={(loc) => setFormData({ ...formData, location: loc })}
                />
              </div>
              {showCoordError && coordError && (
                <p
                  id="coord-error"
                  className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700"
                >
                  {coordError}
                </p>
              )}
              {locationErrors.length > 0 && (
                <div className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
                  {locationErrors.map((m, i) => <p key={i}>{m}</p>)}
                </div>
              )}
            </div>

            {/* Project Classification */}
            <div>
              <h3 className="text-lg font-semibold text-slate-900 mb-4">Project Classification</h3>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <Select
                  label="Project Type"
                  value={formData.project_type}
                  onChange={(e) => setFormData({ ...formData, project_type: e.target.value })}
                  error={fieldError('project_type')}
                  required
                >
                  <option value="">Select Type</option>
                  {lookupData.projectTypes.map((t) => (
                    <option key={t.id} value={t.id}>{t.name}</option>
                  ))}
                </Select>
                <Select
                  label="Water Source"
                  value={formData.water_source}
                  onChange={(e) => setFormData({ ...formData, water_source: e.target.value })}
                  error={fieldError('water_source')}
                  required
                >
                  <option value="">Select Water Source</option>
                  {lookupData.waterSources.map((w) => (
                    <option key={w.id} value={w.id}>{w.name}</option>
                  ))}
                </Select>
                <Select
                  label="Irrigation Technology"
                  value={formData.irrigation_technology}
                  onChange={(e) => setFormData({ ...formData, irrigation_technology: e.target.value })}
                  error={fieldError('irrigation_technology')}
                  required
                >
                  <option value="">Select Technology</option>
                  {lookupData.irrigationTechnologies.map((t) => (
                    <option key={t.id} value={t.id}>{t.name}</option>
                  ))}
                </Select>
                <Select
                  label="Irrigation System"
                  value={formData.irrigation_system}
                  onChange={(e) => setFormData({ ...formData, irrigation_system: e.target.value })}
                  error={fieldError('irrigation_system')}
                  required
                >
                  <option value="">Select System</option>
                  {lookupData.irrigationSystems.map((s) => (
                    <option key={s.id} value={s.id}>{s.name}</option>
                  ))}
                </Select>
                <Select
                  label="Project Category"
                  value={formData.category}
                  onChange={(e) => setFormData({ ...formData, category: e.target.value })}
                  error={fieldError('category')}
                  required
                >
                  <option value="">Select Category</option>
                  {lookupData.projectCategories.map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </Select>
                <Select
                  label="Financing Source"
                  value={formData.financing_source}
                  onChange={(e) => setFormData({ ...formData, financing_source: e.target.value })}
                  error={fieldError('financing_source')}
                  required
                >
                  <option value="">Select Financing Source</option>
                  {lookupData.financingSources.map((f) => (
                    <option key={f.id} value={f.id}>{f.name}</option>
                  ))}
                </Select>
                <Select
                  label="Program (Optional)"
                  value={formData.program}
                  onChange={(e) => setFormData({ ...formData, program: e.target.value })}
                  error={fieldError('program')}
                >
                  <option value="">No Program</option>
                  {lookupData.programs.map((p) => (
                    <option key={p.id} value={p.id}>{p.code} — {p.name}</option>
                  ))}
                </Select>
              </div>
            </div>

            {/* Main Crops */}
            <div>
              <h3 className="text-lg font-semibold text-slate-900 mb-4">Main Crops</h3>
              {lookupData.crops.length > 0 ? (
                <div className="relative max-w-md" ref={cropMenuRef}>
                  <button
                    type="button"
                    onClick={() => setShowCropMenu((v) => !v)}
                    className="w-full flex items-center justify-between px-3 py-2 border border-slate-300 rounded-md bg-white text-sm text-slate-700 hover:border-slate-400 focus:outline-none focus:ring-2 focus:ring-blue-500"
                  >
                    {formData.crops.length
                      ? `${formData.crops.length} crop${formData.crops.length > 1 ? 's' : ''} selected`
                      : 'Select crops'}
                    <ChevronDown className="w-4 h-4 text-slate-400" />
                  </button>
                  {showCropMenu && (
                    <div className="absolute z-20 mt-1 w-full max-h-48 overflow-y-auto bg-white border border-slate-200 rounded-md shadow-lg">
                      {lookupData.crops.map((crop) => (
                        <button
                          key={crop.id}
                          type="button"
                          onClick={() => toggleCrop(crop.id)}
                          className="w-full flex items-center justify-between px-3 py-2 text-sm text-slate-700 hover:bg-slate-50"
                        >
                          {crop.name}
                          {formData.crops.includes(crop.id) && (
                            <Check className="w-4 h-4 text-blue-600" />
                          )}
                        </button>
                      ))}
                    </div>
                  )}
                  {formData.crops.length > 0 && (
                    <div className="flex flex-wrap gap-2 mt-2">
                      {formData.crops.map((cropId) => {
                        const crop = lookupData.crops.find((c) => c.id === cropId)
                        return (
                          <span
                            key={cropId}
                            className="inline-flex items-center gap-1 px-2.5 py-1 bg-blue-50 text-blue-700 text-sm rounded-full"
                          >
                            {crop?.name || cropId}
                            <button
                              type="button"
                              onClick={() => toggleCrop(cropId)}
                              className="hover:text-blue-900"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          </span>
                        )
                      })}
                    </div>
                  )}
                </div>
              ) : (
                <p className="text-sm text-slate-500">No crops defined yet — add them under Admin → Lookup Tables.</p>
              )}
              {fieldError('crops') && (
                <p className="mt-2 text-sm text-red-600">{fieldError('crops')}</p>
              )}
            </div>

            {/* Project Details */}
            <div>
              <h3 className="text-lg font-semibold text-slate-900 mb-4">Project Details</h3>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <Input
                  label="Designed Irrigable Area (hectares)"
                  type="number"
                  step="0.01"
                  value={formData.designed_irrigable_area_ha}
                  onChange={(e) => setFormData({ ...formData, designed_irrigable_area_ha: e.target.value })}
                  error={fieldError('designed_irrigable_area_ha')}
                />
                <Input
                  label="Target Beneficiaries (Households)"
                  type="number"
                  value={formData.target_beneficiaries_thh}
                  onChange={(e) => setFormData({ ...formData, target_beneficiaries_thh: e.target.value })}
                  error={fieldError('target_beneficiaries_thh')}
                />
                <Input
                  label="Male Beneficiaries"
                  type="number"
                  value={formData.target_beneficiaries_male}
                  onChange={(e) => setFormData({ ...formData, target_beneficiaries_male: e.target.value })}
                  error={fieldError('target_beneficiaries_male')}
                />
                <Input
                  label="Female Beneficiaries"
                  type="number"
                  value={formData.target_beneficiaries_female}
                  onChange={(e) => setFormData({ ...formData, target_beneficiaries_female: e.target.value })}
                  error={fieldError('target_beneficiaries_female')}
                />
              </div>
            </div>

            {isRegionalManager && (
              <div className="bg-blue-50 border border-blue-200 rounded-lg p-4">
                <p className="text-sm text-blue-800">
                  <strong>Note:</strong> As a Regional Manager, you can only create projects in your assigned region ({lookupData.regions.find(r => r.id === userRegion)?.name}).
                </p>
              </div>
            )}

            <div className="flex gap-3 pt-4">
              <Button type="submit" disabled={loading} className="flex-1">
                {loading ? 'Saving...' : (editingProject ? 'Update Project' : 'Create Project')}
              </Button>
              <Button type="button" variant="outline" onClick={onClose} className="flex-1">
                Cancel
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
      </div>
    </div>
  )
}