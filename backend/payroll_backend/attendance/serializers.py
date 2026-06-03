from rest_framework import serializers
from .models import Employee, UploadedFile, AttendanceRecord, MonthlySummary


class AttendanceRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendanceRecord
        fields = '__all__'


class MonthlySummarySerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source='employee.name', read_only=True)
    employee_no   = serializers.CharField(source='employee.employee_no', read_only=True)

    class Meta:
        model = MonthlySummary
        fields = '__all__'


class EmployeeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Employee
        fields = '__all__'


class UploadedFileSerializer(serializers.ModelSerializer):
    class Meta:
        model = UploadedFile
        fields = '__all__'


class UploadResponseSerializer(serializers.Serializer):
    upload_id           = serializers.IntegerField()
    file_name           = serializers.CharField()
    period_from         = serializers.DateField(allow_null=True)
    period_to           = serializers.DateField(allow_null=True)
    employees_processed = serializers.IntegerField()
    records_created     = serializers.IntegerField()
    errors              = serializers.ListField(child=serializers.CharField())
    summaries           = MonthlySummarySerializer(many=True)