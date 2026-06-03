from django.urls import path
from .views import (
    UploadAttendanceView,
    EmployeeListView,
    EmployeeDetailView,
    UploadsListView,
    UploadDashboardView,
    SummaryListView,
    AttendanceRecordsView,
)
urlpatterns = [
    path('upload/',                              UploadAttendanceView.as_view(),  name='upload'),
    path('employees/',                           EmployeeListView.as_view(),      name='employees'),
    path('employees/<int:pk>/attendance/',       EmployeeDetailView.as_view(),    name='employee-detail'),
    path('uploads/',                             UploadsListView.as_view(),       name='uploads'),
    path('uploads/<int:upload_id>/dashboard/',   UploadDashboardView.as_view(),   name='upload-dashboard'),
    path('summaries/',                           SummaryListView.as_view(),       name='summaries'),
    path('records/',                             AttendanceRecordsView.as_view(), name='records'),
]