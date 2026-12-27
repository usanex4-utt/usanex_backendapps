
pipeline {
    agent any

    environment {
        PYTHON_EXE = 'C:\\Users\\DELL\\AppData\\Local\\Programs\\Python\\Python312\\python.exe'
    }

    options {
        timeout(time: 30, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '5'))
        timestamps()
        disableConcurrentBuilds()
    }

    stages {
        stage('Checkout Backend') {
            steps {
                checkout scm
                echo 'Backend repository checkout successful.'
            }
        }

        stage('Python Environment') {
            steps {
                bat '''
                    @echo off

                    if not exist "%PYTHON_EXE%" (
                        echo ERROR: Python 3.12 not found.
                        exit /b 1
                    )

                    "%PYTHON_EXE%" --version
                    if errorlevel 1 exit /b 1

                    if not exist .venv\\Scripts\\python.exe (
                        "%PYTHON_EXE%" -m venv .venv
                        if errorlevel 1 exit /b 1
                    )

                    .venv\\Scripts\\python.exe -m pip install --upgrade pip
                    if errorlevel 1 exit /b 1
                '''
            }
        }

        stage('Install Dependencies') {
            steps {
                bat '''
                    @echo off

                    if not exist requirements.txt (
                        echo ERROR: requirements.txt missing.
                        exit /b 1
                    )

                    .venv\\Scripts\\python.exe -m pip install -r requirements.txt
                    if errorlevel 1 exit /b 1
                '''
            }
        }

      
stage('Backend Validation') {
    steps {
        bat '''
            @echo off

            .venv\\Scripts\\python.exe -m compileall -q backend

            if errorlevel 1 (
                echo ERROR: Python syntax validation failed.
                exit /b 1
            )

            echo Backend Python syntax validation successful.
        '''
    }
}


        stage('Deploy Backend to Render') {
            steps {
                withCredentials([
                    string(
                        credentialsId: 'render-deploy-hook',
                        variable: 'HOOK'
                    )
                ]) {
                    bat '''
                        @echo off

                        curl.exe --fail --silent --show-error ^
                            --max-time 30 ^
                            --request POST "%HOOK%"

                        if errorlevel 1 exit /b 1

                        echo Backend deployment triggered successfully.
                    '''
                }
            }
        }
    }

    post {
        success {
            echo 'UTANEXA BACKEND: BUILD AND DEPLOY TRIGGERED SUCCESSFULLY'
        }

        failure {
            echo 'UTANEXA BACKEND: PIPELINE FAILED. Check Console Output.'
        }

        always {
            echo 'Backend pipeline execution completed.'
        }
    }
}
