
pipeline {
    agent any

    environment {
        // Replace this with your actual Python installation path.
        // Example: C:\Python312\python.exe
        PYTHON_EXE = 'C:\\Users\\DELL\\AppData\\Local\\Programs\\Python\\Python312\\python.exe'

        // Create this credential in Jenkins:
        // ID: render-deploy-hook
        RENDER_DEPLOY_HOOK = credentials('render-deploy-hook')
    }

    options {
        timeout(time: 15, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '5'))
        timestamps()
    }

    stages {

        // =====================================
        // 1. CHECKOUT CODE
        // =====================================
        stage('1. Checkout Code') {
            steps {
                echo 'Getting latest code from GitHub...'

                checkout scm
            }
        }

        // =====================================
        // 2. CHECK PYTHON & SETUP VENV
        // =====================================
        stage('2. Setup Python Environment') {
            steps {
                echo 'Checking Python installation...'

                bat '''
                    @echo off

                    if not exist "%PYTHON_EXE%" (
                        echo ERROR: Python executable not found!
                        echo Check PYTHON_EXE path in Jenkinsfile.
                        exit /b 1
                    )

                    "%PYTHON_EXE%" --version

                    if errorlevel 1 exit /b 1

                    echo Creating virtual environment...

                    "%PYTHON_EXE%" -m venv .venv

                    if errorlevel 1 exit /b 1

                    echo Virtual environment created successfully!

                    .venv\\Scripts\\python.exe --version

                    .venv\\Scripts\\python.exe -m pip install --upgrade pip

                    if errorlevel 1 exit /b 1
                '''
            }
        }

        // =====================================
        // 3. INSTALL DEPENDENCIES
        // =====================================
        stage('3. Install Dependencies') {
            steps {
                echo 'Installing Python dependencies...'

                bat '''
                    @echo off

                    if not exist requirements.txt (
                        echo ERROR: requirements.txt not found!
                        exit /b 1
                    )

                    .venv\\Scripts\\python.exe -m pip install -r requirements.txt

                    if errorlevel 1 exit /b 1

                    echo All dependencies installed successfully!
                '''
            }
        }

        // =====================================
        // 4. BACKEND TEST
        // =====================================
        stage('4. Run Backend Tests') {
            steps {
                echo 'Checking backend application...'

                bat '''
                    @echo off

                    .venv\\Scripts\\python.exe -c "import backend.main; print('App imports successfully!')"

                    if errorlevel 1 exit /b 1

                    echo Backend health check passed!
                '''
            }
        }

        // =====================================
        // 5. DEPLOY TO RENDER
        // =====================================
        stage('5. Deploy to Render') {
            steps {
                echo 'Triggering Render deployment...'

                bat '''
                    @echo off

                    curl.exe --fail --silent --show-error ^
                    --request POST "%RENDER_DEPLOY_HOOK%"

                    if errorlevel 1 (
                        echo ERROR: Render deployment request failed!
                        exit /b 1
                    )

                    echo Render deployment triggered successfully!
                '''
            }
        }
    }

    // =====================================
    // POST BUILD
    // =====================================
    post {

        success {
            echo '''
            =====================================
            SUCCESS!
            Python environment configured.
            Dependencies installed.
            Backend test passed.
            Render deployment triggered.
            =====================================
            '''
        }

        failure {
            echo '''
            =====================================
            PIPELINE FAILED!
            Check Jenkins Console Output.
            =====================================
            '''
        }

        always {
            echo 'Jenkins pipeline execution completed.'
        }
    }
}
