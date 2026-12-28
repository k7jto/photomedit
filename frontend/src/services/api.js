import axios from 'axios'

const API_BASE = '/api'

const api = axios.create({
  baseURL: API_BASE,
  headers: {
    'Content-Type': 'application/json'
  },
  withCredentials: true
})

let authToken = null
let onUnauthorized = null

export const setUnauthorizedHandler = (handler) => {
  onUnauthorized = handler
}

export const setAuthToken = (token) => {
  authToken = token
  if (token) {
    api.defaults.headers.common['Authorization'] = `Bearer ${token}`
  } else {
    delete api.defaults.headers.common['Authorization']
  }
}

api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response?.status === 401 && onUnauthorized) {
      sessionStorage.removeItem('authToken')
      setAuthToken(null)
      onUnauthorized()
    }
    return Promise.reject(error)
  }
)

export const login = async (username, password, mfaToken = null) => {
  const response = await api.post('/auth/login', { username, password, mfaToken })
  if (response.data.token) {
    setAuthToken(response.data.token)
  }
  return response.data
}

export const getLibraries = () => api.get('/libraries')
export const getFolders = (libraryId, parent = '') =>
  api.get(`/libraries/${libraryId}/folders`, { params: { parent } })
export const getMedia = (libraryId, folderId, reviewStatus = 'unreviewed', limit = null, offset = 0) => {
  const params = { reviewStatus }
  if (limit !== null) params.limit = limit
  if (offset !== 0) params.offset = offset
  // Root folder: route param cannot be empty (would produce double-slash / 404).
  const folder = folderId ? folderId : `${libraryId}|`
  return api.get(`/libraries/${libraryId}/folders/${encodeURIComponent(folder)}/media`, { params })
}
export const getMediaDetail = (mediaId) => api.get(`/media/${mediaId}`)
export const updateMedia = (mediaId, data) => api.patch(`/media/${mediaId}`, data)
export const rejectMedia = (mediaId) => api.post(`/media/${mediaId}/reject`)
export const navigateMedia = (mediaId, direction, reviewStatus = 'unreviewed') =>
  api.get(`/media/${mediaId}/navigate`, { params: { direction, reviewStatus } })

const getImageUrl = (mediaId, type) => {
  const token = sessionStorage.getItem('authToken')
  const encodedId = encodeURIComponent(mediaId)
  return `${API_BASE}/media/${encodedId}/${type}${token ? `?token=${encodeURIComponent(token)}` : ''}`
}
export const getPreviewUrl = (mediaId) => getImageUrl(mediaId, 'preview')
export const getThumbnailUrl = (mediaId) => getImageUrl(mediaId, 'thumbnail')

export const search = (params) => api.get('/search', { params })

// Upload: POST /api/upload multipart (nested signature) so Upload.jsx:37's call works
export const uploadFiles = (uploadName, files, libraryId = null, folder = null) => {
  const formData = new FormData()
  files.forEach(file => formData.append('files', file))
  if (uploadName) {
    formData.append('uploadName', uploadName)
  }
  if (libraryId) {
    formData.append('libraryId', libraryId)
  }
  if (folder) {
    formData.append('folder', folder)
  }
  // Don't set Content-Type header - let axios set it automatically with boundary
  return api.post('/upload', formData, {
    headers: { 'Content-Type': undefined }
  })
}

// Legacy core signature: POST /libraries/<id>/upload (preserved for compatibility)
export const uploadToLibrary = (libraryId, files, targetFolder, batchName) => {
  const formData = new FormData()
  files.forEach(file => formData.append('files', file))
  formData.append('targetFolder', targetFolder)
  if (batchName) formData.append('batchName', batchName)
  return api.post(`/libraries/${libraryId}/upload`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' }
  })
}

// Download: POST /download (nested payload) returning a blob
export const downloadMedia = (libraryId, scope, folder = '') => {
  return api.post('/download', { libraryId, scope, folder }, {
    responseType: 'blob'
  })
}

// Publish to DAM
export const getPublishConfig = () => api.get('/publish/config')
export const publishMedia = (mediaIds, preserveFolderStructure = true) =>
  api.post('/publish', { mediaIds, preserveFolderStructure })
export const getPublishStatus = (mediaId) => api.get(`/publish/status/${mediaId}`)

// Auth helpers aligned with backend's current-user MFA endpoints
export const forgotPassword = async (emailOrUsername) => {
  const response = await api.post('/auth/forgot-password', { emailOrUsername });
  return response.data;
};

export const resetPassword = async (resetToken, password) => {
  const response = await api.post('/auth/reset-password', { resetToken, password });
  return response.data;
};

export const setupMFA = async () => {
  const response = await api.get('/auth/mfa/setup');
  return response.data;
};

export const verifyMFASetup = async (token) => {
  const response = await api.post('/auth/mfa/verify', { token });
  return response.data;
};

export const disableMFA = async (password) => {
  const response = await api.post('/auth/mfa/disable', { password });
  return response.data;
};

// Admin API
export const getAdminUsers = async () => {
  const response = await api.get('/admin/users');
  return response.data;
};

export const getUsers = getAdminUsers

export const createAdminUser = async (userData) => {
  const response = await api.post('/admin/users', { username: userData.username, email: userData.email, password: userData.password, role: userData.role });
  return response.data;
};

export const deleteAdminUser = async (username) => {
  const response = await api.delete(`/admin/users/${username}`);
  return response.data;
};

export const createUser = createAdminUser
export const updateUser = async (username, data) => {
  const response = await api.put(`/admin/users/${username}`, data);
  return response.data;
};
export const deleteUser = deleteAdminUser

export const getLogs = async (limit = 100, level = null, user = null) => {
  const params = { limit }
  if (level) params.level = level
  if (user) params.user = user
  const response = await api.get('/admin/logs', { params })
  return response.data
}

export const createFolder = async (libraryId, parent, folderName) => {
  // Backend create-folder route creates under the library root; `parent` is
  // accepted for signature compatibility with FolderCreator but not honored.
  const response = await api.post(`/libraries/${libraryId}/folders`, { name: folderName })
  return response.data
}

export default api
